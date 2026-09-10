"""
mapping.py — turns raw printer motion data into a toy intensity value
(0-20, matching Lovense's strength scale) plus discrete event pulses.

Two layers, same pattern as RiskOfHaptics:
  - continuous base intensity, smoothed (EMA) so it feels like a wave
    instead of a seizure
  - event pulses (retraction, z-hop, print start/end) layered on top
    as short overrides
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field


@dataclass
class MappingConfig:
    min_velocity: float = 0.0        # mm/s floor, below this = intensity 0
    max_velocity: float = 150.0      # mm/s ceiling fallback, used until Klipper
                                      # reports a cap (or if use_printer_cap=False)
    use_printer_cap: bool = True     # scale by % of Klipper's own max_velocity
                                      # instead of the fixed max_velocity above
    ema_alpha: float = 0.25          # smoothing factor, lower = smoother/slower

    # what drives the base intensity - "velocity" (raw speed), "fluidity"
    # (how consistent the toolhead's direction is - smooth curves/perimeters
    # score high, jerky zigzag infill scores low), or "mix" of both weighted
    # by mix_ratio. All three feed the same EMA above, so ema_alpha governs
    # smoothing regardless of which profile is active.
    profile: str = "velocity"
    mix_ratio: float = 0.5           # 0.0 = pure velocity, 1.0 = pure fluidity

    min_strength: int = 0
    max_strength: int = 20

    # event pulse settings
    retraction_pulse_strength: int = 14
    retraction_pulse_seconds: float = 0.3
    zhop_pulse_strength: int = 18
    zhop_pulse_seconds: float = 0.6
    print_start_ramp_seconds: float = 3.0


@dataclass
class _PulseState:
    strength: int = 0
    until: float = 0.0  # epoch seconds


class IntensityMapper:
    def __init__(self, config: MappingConfig | None = None):
        self.cfg = config or MappingConfig()
        self._ema: float | None = None
        self._active_pulse = _PulseState()
        self._last_e = None
        self._last_z = None
        self._last_xy: tuple[float, float] | None = None
        self._last_direction: tuple[float, float] | None = None
        self._last_fluidity_strength = 0

    def reset(self) -> None:
        self._ema = None
        self._active_pulse = _PulseState()
        self._last_e = None
        self._last_z = None
        self._last_xy = None
        self._last_direction = None
        self._last_fluidity_strength = 0

    def _velocity_to_strength(self, velocity: float, velocity_cap: float | None) -> int:
        cfg = self.cfg
        if cfg.use_printer_cap and velocity_cap and velocity_cap > 0:
            cap = velocity_cap
        else:
            cap = cfg.max_velocity
        span = max(cap - cfg.min_velocity, 1e-6)
        pct = max(0.0, min(1.0, (velocity - cfg.min_velocity) / span))
        return round(cfg.min_strength + pct * (cfg.max_strength - cfg.min_strength))

    def _fluidity_to_strength(self, position: list[float]) -> int:
        """How erratic the toolhead's direction of travel is, move to move.
        A straight line or gentle curve (fluid) scores low; a sharp
        reversal (typical of dense zigzag infill - zippy, jerky) scores
        high. Holds its last value between direction-bearing moves (e.g.
        retraction-only extruder moves don't carry a direction).
        """
        cfg = self.cfg
        x, y, _z, _e = position

        if self._last_xy is not None:
            dx, dy = x - self._last_xy[0], y - self._last_xy[1]
            dist = math.hypot(dx, dy)
            if dist > 1e-6:
                direction = (dx / dist, dy / dist)
                if self._last_direction is not None:
                    cos_sim = direction[0] * self._last_direction[0] + direction[1] * self._last_direction[1]
                    zippiness_pct = max(0.0, min(1.0, (1.0 - cos_sim) / 2.0))
                    self._last_fluidity_strength = round(
                        cfg.min_strength + zippiness_pct * (cfg.max_strength - cfg.min_strength)
                    )
                self._last_direction = direction
        self._last_xy = (x, y)
        return self._last_fluidity_strength

    def _detect_events(self, position: list[float]) -> _PulseState | None:
        """Cheap event detection from position deltas.
        position = [x, y, z, e]
        """
        cfg = self.cfg
        _, _, z, e = position

        pulse: _PulseState | None = None

        if self._last_e is not None and e < self._last_e - 0.05:
            # extruder moved backward -> retraction
            pulse = _PulseState(
                strength=cfg.retraction_pulse_strength,
                until=time.monotonic() + cfg.retraction_pulse_seconds,
            )

        if self._last_z is not None and z > self._last_z + 0.05:
            # z increased -> layer change / z-hop
            pulse = _PulseState(
                strength=cfg.zhop_pulse_strength,
                until=time.monotonic() + cfg.zhop_pulse_seconds,
            )

        self._last_e = e
        self._last_z = z
        return pulse

    def update(self, velocity: float, position: list[float], velocity_cap: float | None = None) -> int:
        """Feed one motion sample, get back a toy strength 0-20.
        Call this on every MotionSample from MoonrakerClient. velocity_cap
        is Klipper's currently configured max_velocity, used to scale by
        percentage-of-cap instead of a hardcoded mm/s ceiling.
        """
        cfg = self.cfg

        # base continuous intensity, EMA smoothed - the smoothing here
        # applies no matter which profile below produced the raw value
        velocity_strength = self._velocity_to_strength(velocity, velocity_cap)
        fluidity_strength = self._fluidity_to_strength(position)

        if cfg.profile == "fluidity":
            raw_strength = fluidity_strength
        elif cfg.profile == "mix":
            ratio = max(0.0, min(1.0, cfg.mix_ratio))
            raw_strength = round(velocity_strength * (1 - ratio) + fluidity_strength * ratio)
        else:
            raw_strength = velocity_strength

        if self._ema is None:
            self._ema = float(raw_strength)
        else:
            self._ema += cfg.ema_alpha * (raw_strength - self._ema)
        base = round(self._ema)

        # event pulses override the base value while active
        new_pulse = self._detect_events(position)
        now = time.monotonic()
        if new_pulse is not None:
            self._active_pulse = new_pulse
        result = max(base, self._active_pulse.strength) if self._active_pulse.until > now else base

        # event pulse strengths are fixed absolutes, not derived from
        # cfg.max_strength, so they need their own clamp against it
        return max(cfg.min_strength, min(cfg.max_strength, result))
