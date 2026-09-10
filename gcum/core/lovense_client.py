"""
lovense_client.py — sends strength commands to the Lovense app's local
"Game Mode" LAN API, plain HTTP on port 20010.

Commands must be POSTed as JSON (not GET+querystring) or the app's HTTP
server just resets the connection with no response. The app also has to
have Game Mode actively toggled on and its listener bound - if GCUM was
started (or Game Mode toggled) before that happened, or the app got
backgrounded/killed, the port refuses connections until you restart the
Lovense app.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import requests

log = logging.getLogger("gcum.lovense")


@dataclass
class LovenseConfig:
    host: str = "127.0.0.1"
    port: int = 20010  # Lovense Game Mode's plain-HTTP port
    timeout_seconds: float = 1.5
    # rate limit floor - don't spam the toy faster than this even if the
    # mapper wants to. Lovense hardware doesn't love rapid-fire commands.
    min_send_interval: float = 0.2

    @property
    def base_url(self) -> str:
        return f"http://{self.host}:{self.port}"


class LovenseClient:
    def __init__(self, config: LovenseConfig | None = None):
        self.cfg = config or LovenseConfig()
        self._last_sent_strength: int | None = None
        self._last_sent_time: float = 0.0

    def send_strength(self, strength: int, duration_seconds: float = 0.0) -> bool:
        """Send a vibrate command. strength is 0-20. duration=0 means
        'hold until next command' rather than a timed burst.
        Rate-limited and de-duplicated so we don't hammer the API
        with identical repeated values.
        """
        strength = max(0, min(20, strength))
        now = time.monotonic()

        if strength == self._last_sent_strength:
            return True  # nothing changed, skip the network call entirely
        if now - self._last_sent_time < self.cfg.min_send_interval:
            return False  # rate limited, caller can retry next tick

        body = {
            "command": "Function",
            "action": f"Vibrate:{strength}",
            "timeSec": duration_seconds,
            "apiVer": 1,
        }
        try:
            resp = requests.post(
                f"{self.cfg.base_url}/command",
                json=body,
                timeout=self.cfg.timeout_seconds,
            )
            resp.raise_for_status()
            self._last_sent_strength = strength
            self._last_sent_time = now
            return True
        except requests.RequestException as exc:
            log.warning("lovense send failed: %s", exc)
            return False

    def stop(self) -> bool:
        try:
            resp = requests.post(
                f"{self.cfg.base_url}/command",
                json={"command": "Function", "action": "Stop", "timeSec": 0, "apiVer": 1},
                timeout=self.cfg.timeout_seconds,
            )
            resp.raise_for_status()
            self._last_sent_strength = 0
            return True
        except requests.RequestException as exc:
            log.warning("lovense stop failed: %s", exc)
            return False
