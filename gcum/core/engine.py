"""
engine.py — the actual pipeline. Wires MoonrakerClient -> IntensityMapper
-> LovenseClient, and keeps a small rolling state object the UI thread
can read from (position, velocity, current strength, connection status,
recent history for the graph).

Runs on its own asyncio event loop in a background thread so the PySide6
UI thread never blocks on network I/O.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import deque
from dataclasses import dataclass, field

from .lovense_client import LovenseClient, LovenseConfig
from .mapping import IntensityMapper, MappingConfig
from .moonraker_client import MoonrakerClient, MotionSample

log = logging.getLogger("gcum.engine")


@dataclass
class EngineState:
    connected_moonraker: bool = False
    lovense_ok: bool = True
    print_state: str | None = None
    progress: float | None = None  # 0.0-1.0, how far through the current print
    velocity: float = 0.0
    velocity_cap: float | None = None  # Klipper's reported max_velocity, if known
    position: list[float] = field(default_factory=lambda: [0.0, 0.0, 0.0, 0.0])
    strength: int = 0
    killed: bool = False  # emergency stop engaged - output forced to 0 until re-armed
    last_error: str | None = None       # short human-readable description of the latest problem
    last_error_hint: str | None = None  # actionable fix suggestion to go with it
    last_error_time: float = 0.0        # time.monotonic(), so the UI can expire stale errors
    history: deque = field(default_factory=lambda: deque(maxlen=600))  # ~last 60-120s at 5-10hz


class GcumEngine:
    def __init__(
        self,
        moonraker_host: str,
        moonraker_port: int = 7125,
        mapping_config: MappingConfig | None = None,
        lovense_config: LovenseConfig | None = None,
        dry_run: bool = True,
    ):
        self.state = EngineState()
        self._state_lock = threading.Lock()

        self._mapper = IntensityMapper(mapping_config)
        self._lovense = LovenseClient(lovense_config)
        self._moonraker = MoonrakerClient(moonraker_host, moonraker_port)
        self._moonraker.on_sample(self._on_sample)

        self.dry_run = dry_run  # when True, never actually hits the Lovense API
        self.max_output_strength = 20  # user's personal intensity cap, 0-20; the mapper rescales its whole curve to use this as 100%
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event = threading.Event()

    # ---- lifecycle -------------------------------------------------

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop_event.set()
        if self._loop is not None:
            asyncio.run_coroutine_threadsafe(self._moonraker.close(), self._loop)
        if not self.dry_run:
            self._lovense.stop()

    # ---- safety ------------------------------------------------------

    def emergency_stop(self) -> None:
        """Kill switch: force output to 0 immediately and refuse to send
        anything further until rearm() is called."""
        with self._state_lock:
            self.state.killed = True
            self.state.strength = 0
        if not self.dry_run:
            self._lovense.stop()

    def rearm(self) -> None:
        with self._state_lock:
            self.state.killed = False

    def _set_error(self, message: str, hint: str) -> None:
        """Record the latest problem for the UI's error banner. No explicit
        clear-on-success - the UI expires this by age (see EngineState docs),
        so a recurring failure stays visible and a resolved one just ages out.
        """
        with self._state_lock:
            self.state.last_error = message
            self.state.last_error_hint = hint
            self.state.last_error_time = time.monotonic()

    def set_moonraker_target(self, host: str, port: int = 7125) -> None:
        """Point the engine at a different Moonraker/Klipper host, forcing
        a reconnect if it's currently connected (or retrying)."""
        self._moonraker.set_target(host, port)
        with self._state_lock:
            self.state.connected_moonraker = False
        if self._loop is not None:
            asyncio.run_coroutine_threadsafe(self._moonraker.close(), self._loop)

    def set_lovense_target(self, host: str, port: int = 20010) -> None:
        """Point the engine at a different Lovense Game Mode host/port."""
        self._lovense.cfg.host = host
        self._lovense.cfg.port = port

    def _run_loop(self) -> None:
        self._loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self._loop)
        try:
            self._loop.run_until_complete(self._main())
        except Exception:
            log.exception("engine loop crashed")

    async def _main(self) -> None:
        while not self._stop_event.is_set():
            try:
                await self._moonraker.connect()
                with self._state_lock:
                    self.state.connected_moonraker = True
                await self._moonraker.run_forever()
            except Exception as exc:
                log.warning("moonraker connection lost/failed: %s", exc)
                with self._state_lock:
                    self.state.connected_moonraker = False
                    self.state.strength = 0
                # motion samples stop arriving on disconnect, so without this
                # the toy would just hold its last strength forever
                if not self.dry_run:
                    self._lovense.stop()
                self._set_error(
                    "can't reach Moonraker",
                    "Check the Moonraker IP/port in Settings, and make sure "
                    "Moonraker/Klipper is running and reachable on your network.",
                )
                await asyncio.sleep(3)  # backoff, then retry

    # ---- data flow ---------------------------------------------------

    def _on_sample(self, sample: MotionSample) -> None:
        # the intensity cap becomes the new 100% for the mapping curve
        # (not a post-hoc clamp), so lowering it keeps full nuance across
        # the smaller range instead of just flattening the top off
        self._mapper.cfg.max_strength = self.max_output_strength
        strength = self._mapper.update(sample.live_velocity, sample.live_position, sample.max_velocity)

        with self._state_lock:
            killed = self.state.killed

        if killed:
            strength = 0
        elif not self.dry_run:
            if not self._lovense.send_strength(strength):
                self._set_error(
                    "couldn't reach the Lovense app",
                    "Check the Lovense app IP/port in Settings, make sure Game "
                    "Mode is on, and that the app is open/unlocked on the phone "
                    "(it can stop listening in the background).",
                )

        with self._state_lock:
            self.state.velocity = sample.live_velocity
            self.state.velocity_cap = sample.max_velocity
            self.state.position = sample.live_position
            self.state.print_state = sample.print_state
            self.state.progress = sample.progress
            self.state.strength = strength
            self.state.history.append((time.monotonic(), sample.live_velocity, strength))

    def snapshot(self) -> EngineState:
        """Thread-safe copy-ish read for the UI to poll on a QTimer."""
        with self._state_lock:
            return EngineState(
                connected_moonraker=self.state.connected_moonraker,
                lovense_ok=self.state.lovense_ok,
                print_state=self.state.print_state,
                progress=self.state.progress,
                velocity=self.state.velocity,
                velocity_cap=self.state.velocity_cap,
                position=list(self.state.position),
                strength=self.state.strength,
                killed=self.state.killed,
                last_error=self.state.last_error,
                last_error_hint=self.state.last_error_hint,
                last_error_time=self.state.last_error_time,
                history=deque(self.state.history, maxlen=self.state.history.maxlen),
            )

    def test_pulse(self, strength: int = 15, seconds: float = 1.0) -> None:
        """Manual 'test pulse' button hook."""
        with self._state_lock:
            killed = self.state.killed
        if killed:
            log.info("test pulse ignored: kill switch engaged")
            return
        strength = min(strength, self.max_output_strength)
        if self.dry_run:
            log.info("[dry-run] would pulse at strength=%s for %ss", strength, seconds)
            return
        self._lovense.send_strength(strength, duration_seconds=seconds)
