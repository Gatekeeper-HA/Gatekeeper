"""Tell the owner when the camera's video stops, and when it comes back.

A Wi-Fi doorbell can drop off the network for hours (a weak signal, the router, a stuck
camera). Own perception then reconnects forever and Gatekeeper stays healthy, but nobody
at the door can be seen or greeted, and the household believes the door is watched. So
when own perception has had no frame for ``CAMERA_DOWN_ALERT_MINUTES``, the owner gets
one notification, and a quieter one when the video is back. Both are logged as warnings
(``camera watch: …``), for the daily report.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Sequence

from gatekeeper.notify import Notification

log = logging.getLogger(__name__)


class CameraWatch:
    def __init__(
        self,
        last_frame: Callable[[], float | None],
        backends: Sequence,
        down_after: float,
        *,
        camera: str = "front door",
        clock: Callable[[], float] = time.time,
    ) -> None:
        """``last_frame``: when the newest frame came (``clock`` time), None before the
        first. ``down_after``: seconds without a frame before the owner is told."""
        self._last_frame = last_frame
        self.backends = list(backends)
        self.down_after = down_after
        self.camera = camera.replace("_", " ")
        self._clock = clock
        self._started = clock()
        self._down_since: float | None = None  # set once the owner was told

    def check(self) -> None:
        now = self._clock()
        last = self._last_frame()
        since = self._started if last is None else max(last, self._started)
        if self._down_since is None:
            if now - since >= self.down_after:
                self._down_since = since
                minutes = (now - since) / 60
                log.warning("camera watch: no video for %.0f min; telling the owner", minutes)
                self._send(
                    Notification(
                        title=f"The {self.camera} camera is down",
                        message=(
                            f"No video from the {self.camera} camera for {minutes:.0f} min: "
                            "nobody at the door can be seen or greeted, and the doorbell "
                            "button may not be heard. Check its power and Wi-Fi, or restart it."
                        ),
                        tags=["warning"],
                        priority=4,
                    )
                )
        elif last is not None and last > self._down_since and now - last < self.down_after:
            minutes = (last - self._down_since) / 60
            self._down_since = None
            log.warning("camera watch: video back after %.0f min", minutes)
            self._send(
                Notification(
                    title=f"The {self.camera} camera is back",
                    message=f"Video from the {self.camera} camera is back after {minutes:.0f} min.",
                    tags=["white_check_mark"],
                    priority=2,
                )
            )

    def _send(self, notification: Notification) -> None:
        for backend in self.backends:
            if not getattr(backend, "active", True):
                continue  # the app's notifications, with no phone to send to
            try:
                backend.send(notification, None)
            except Exception as e:
                log.error("camera watch: notification via %s failed: %s", backend.name, e)

    def run_forever(self, every: float = 30.0, sleep: Callable[[float], None] = time.sleep):
        while True:
            sleep(every)
            try:
                self.check()
            except Exception:
                log.exception("camera watch failed")
