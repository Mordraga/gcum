"""
moonraker_client.py — thin async wrapper around the Moonraker JSON-RPC
websocket. Subscribes to `motion_report` (and optionally `toolhead`) and
fires a callback with live velocity/position on every update.

No polling. Moonraker pushes updates whenever the printer state changes,
so this is genuinely real-time, not "real-time-ish".
"""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass
from typing import Callable, Optional

import websockets

log = logging.getLogger("gcum.moonraker")


@dataclass
class MotionSample:
    live_position: list[float]      # [x, y, z, e]
    live_velocity: float            # mm/s, scalar
    live_extruder_velocity: float
    print_state: Optional[str] = None  # "printing" / "paused" / "standby" etc
    max_velocity: Optional[float] = None  # printer's configured velocity cap, mm/s
    progress: Optional[float] = None  # 0.0-1.0, how far through the current print


class MoonrakerClient:
    def __init__(self, host: str, port: int = 7125, use_ssl: bool = False):
        self.host = host
        self.port = port
        self.use_ssl = use_ssl
        self.uri = self._build_uri(host, port, use_ssl)
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._callbacks: list[Callable[[MotionSample], None]] = []
        self._req_id = 0
        self._running = False
        # notify_status_update only pushes changed sub-objects, so cache the
        # last known value of anything that doesn't change every tick
        self._last_print_state: Optional[str] = None
        self._last_max_velocity: Optional[float] = None
        self._last_progress: Optional[float] = None

    @staticmethod
    def _build_uri(host: str, port: int, use_ssl: bool) -> str:
        scheme = "wss" if use_ssl else "ws"
        return f"{scheme}://{host}:{port}/websocket"

    def set_target(self, host: str, port: int = 7125, use_ssl: bool = False) -> None:
        """Point future connections at a different Moonraker host/port.
        Doesn't touch an already-open connection - call close() (or let the
        engine's reconnect loop do it) to force a reconnect on the new target.
        """
        self.host = host
        self.port = port
        self.use_ssl = use_ssl
        self.uri = self._build_uri(host, port, use_ssl)

    def on_sample(self, callback: Callable[[MotionSample], None]) -> None:
        """Register a callback fired on every motion_report update."""
        self._callbacks.append(callback)

    async def connect(self) -> None:
        self._ws = await websockets.connect(self.uri, ping_interval=10)
        self._running = True
        await self._subscribe()
        log.info("connected to moonraker at %s", self.uri)

    async def _subscribe(self) -> None:
        assert self._ws is not None
        self._req_id += 1
        sub_request = {
            "jsonrpc": "2.0",
            "method": "printer.objects.subscribe",
            "params": {
                "objects": {
                    "motion_report": ["live_position", "live_velocity", "live_extruder_velocity"],
                    "print_stats": ["state"],
                    "toolhead": ["max_velocity"],
                    "virtual_sdcard": ["progress"],
                }
            },
            "id": self._req_id,
        }
        await self._ws.send(json.dumps(sub_request))

    async def run_forever(self) -> None:
        """Main receive loop. Call this as an asyncio task."""
        if self._ws is None:
            await self.connect()
        assert self._ws is not None

        async for raw in self._ws:
            try:
                msg = json.loads(raw)
            except json.JSONDecodeError:
                continue
            self._handle_message(msg)

    def _handle_message(self, msg: dict) -> None:
        # subscription push updates arrive as method="notify_status_update"
        if msg.get("method") == "notify_status_update":
            params = msg.get("params", [])
            if not params:
                return
            status = params[0]
            self._maybe_emit(status)
        # initial response to printer.objects.subscribe also carries a status snapshot
        elif "result" in msg and isinstance(msg["result"], dict):
            status = msg["result"].get("status", {})
            if status:
                self._maybe_emit(status)

    def _maybe_emit(self, status: dict) -> None:
        print_stats = status.get("print_stats") or {}
        if "state" in print_stats:
            self._last_print_state = print_stats["state"]

        toolhead = status.get("toolhead") or {}
        if "max_velocity" in toolhead:
            self._last_max_velocity = toolhead["max_velocity"]

        virtual_sdcard = status.get("virtual_sdcard") or {}
        if "progress" in virtual_sdcard:
            self._last_progress = virtual_sdcard["progress"]

        motion = status.get("motion_report", {})
        if not motion:
            return
        sample = MotionSample(
            live_position=motion.get("live_position", [0, 0, 0, 0]),
            live_velocity=motion.get("live_velocity", 0.0),
            live_extruder_velocity=motion.get("live_extruder_velocity", 0.0),
            print_state=self._last_print_state,
            max_velocity=self._last_max_velocity,
            progress=self._last_progress,
        )
        for cb in self._callbacks:
            cb(sample)

    async def close(self) -> None:
        self._running = False
        if self._ws is not None:
            await self._ws.close()


# quick manual test: `python -m gcum.core.moonraker_client <host>`
if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO)
    host = sys.argv[1] if len(sys.argv) > 1 else "localhost"

    async def _main():
        client = MoonrakerClient(host)
        client.on_sample(lambda s: print(f"v={s.live_velocity:.2f} pos={s.live_position} state={s.print_state}"))
        await client.run_forever()

    asyncio.run(_main())
