import logging

from gatekeeper.camera_watch import CameraWatch


class Backend:
    name = "fake"

    def __init__(self, active=True, fail=False):
        self.active = active
        self.fail = fail
        self.sent = []

    def send(self, notification, image):
        if self.fail:
            raise OSError("no route")
        self.sent.append(notification)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def watch(backends, frames, clock, down_after=900):
    return CameraWatch(
        lambda: frames[-1] if frames else None,
        backends,
        down_after,
        camera="front_door",
        clock=clock,
    )


def test_tells_the_owner_once_when_the_video_stops_and_once_when_it_is_back(caplog):
    caplog.set_level(logging.WARNING)
    clock, frames, backend = Clock(), [1000.0], Backend()
    w = watch([backend], frames, clock)
    clock.now = 1000 + 899
    w.check()
    assert backend.sent == []  # not yet
    clock.now = 1000 + 900
    w.check()
    clock.now = 1000 + 5000
    w.check()  # still down: no repeat
    assert [n.title for n in backend.sent] == ["The front door camera is down"]
    assert backend.sent[0].priority == 4
    assert "15 min" in backend.sent[0].message
    frames.append(1000 + 6000)
    clock.now = 1000 + 6001
    w.check()
    w.check()
    assert [n.title for n in backend.sent][1:] == ["The front door camera is back"]
    assert "back after 100 min" in backend.sent[1].message
    assert backend.sent[1].priority == 2
    assert "camera watch: no video for 15 min; telling the owner" in caplog.text
    assert "camera watch: video back after 100 min" in caplog.text


def test_frames_coming_keep_it_quiet():
    clock, frames, backend = Clock(), [], Backend()
    w = watch([backend], frames, clock)
    for t in range(1000, 10000, 60):
        frames.append(float(t))
        clock.now = t + 1.0
        w.check()
    assert backend.sent == []


def test_no_frame_since_start_counts_from_the_start():
    clock, frames, backend = Clock(), [], Backend()
    w = watch([backend], frames, clock)
    clock.now = 1000 + 900
    w.check()
    assert [n.title for n in backend.sent] == ["The front door camera is down"]


def test_skips_inactive_backends_and_survives_a_failing_one():
    clock, frames = Clock(), [1000.0]
    inactive, failing, ok = Backend(active=False), Backend(fail=True), Backend()
    w = watch([inactive, failing, ok], frames, clock)
    clock.now = 1000 + 1000
    w.check()
    assert inactive.sent == [] and len(ok.sent) == 1
