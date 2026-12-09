"""keep_logs, day_log and kept_logs (scripts/rig/lib.sh), run with a fake docker on the PATH."""

import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from gatekeeper import report

REPO = Path(__file__).resolve().parents[1]
BASH = shutil.which("bash")
pytestmark = pytest.mark.skipif(
    BASH is None or os.name == "nt", reason="needs a POSIX bash with GNU date and stat"
)

# A container's id is in $FAKE/id-<name> (none: no such container). Its log is
# $FAKE/log-<name>, and with --timestamps $FAKE/tslog-<name>.
DOCKER = r"""#!/bin/bash
case "$1" in
  inspect) name=${@: -1}; cat "$FAKE/id-$name" 2>/dev/null || exit 1 ;;
  logs)
    name=${@: -1}
    if [ "$2" = --timestamps ]; then cat "$FAKE/tslog-$name"; else cat "$FAKE/log-$name"; fi ;;
esac
"""


def stamp(seconds_ago: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S.123456789Z", time.gmtime(time.time() - seconds_ago))


@pytest.fixture
def rig(tmp_path):
    stack = tmp_path / "stack"
    (stack / "scripts" / "rig").mkdir(parents=True)
    shutil.copy(REPO / "scripts" / "rig" / "lib.sh", stack / "scripts" / "rig" / "lib.sh")
    (stack / ".env").write_text("SERVER_IP=127.0.0.1\n")
    fake, bin_ = tmp_path / "fake", tmp_path / "bin"
    fake.mkdir()
    bin_.mkdir()
    (bin_ / "docker").write_text(DOCKER)
    (bin_ / "docker").chmod(0o755)

    def run(command: str) -> str:
        env = {
            **os.environ,
            "PATH": f"{bin_}:{os.environ['PATH']}",
            "FAKE": str(fake),
            "XDG_STATE_HOME": str(tmp_path / "state"),
        }
        script = f'set -euo pipefail; . "{stack}/scripts/rig/lib.sh"; {command}'  # as the scripts
        return subprocess.run(
            [BASH, "-c", script], env=env, check=True, capture_output=True, text=True
        ).stdout

    run.fake, run.logs = fake, tmp_path / "state" / "gatekeeper" / "logs"
    return run


def test_a_replaced_containers_log_is_kept_for_the_day(rig):
    (rig.fake / "id-gatekeeper").write_text("aaaaaaaaaaaa0123\n")
    (rig.fake / "tslog-gatekeeper").write_text(
        f"{stamp(30 * 3600)} too old: before the report's window\n"
        f"{stamp(3600)} 2026-10-23 18:00:00,000 ERROR   gatekeeper.app [-] boom\n"
        f"{stamp(3599)} Traceback (most recent call last):\n"
        f'{stamp(3599)}   File "app.py", line 1, in <module>\n'
    )
    rig("keep_logs")
    assert [p.name for p in rig.logs.glob("*.log")] == ["gatekeeper-aaaaaaaaaaaa.log"]

    # The deploy recreated Gatekeeper.
    (rig.fake / "id-gatekeeper").write_text("bbbbbbbbbbbb4567\n")
    (rig.fake / "log-gatekeeper").write_text("after the deploy\n")

    assert rig("day_log gatekeeper").splitlines() == [
        "2026-10-23 18:00:00,000 ERROR   gatekeeper.app [-] boom",
        "Traceback (most recent call last):",
        '  File "app.py", line 1, in <module>',
        "after the deploy",
    ]
    assert rig("kept_logs").strip() == '["gatekeeper"]'


def test_a_restart_that_kept_the_container_adds_nothing(rig):
    (rig.fake / "id-gatekeeper").write_text("aaaaaaaaaaaa0123\n")
    (rig.fake / "tslog-gatekeeper").write_text(f"{stamp(60)} saved\n")
    (rig.fake / "log-gatekeeper").write_text("the same container's log\n")
    rig("keep_logs")

    assert rig("day_log gatekeeper").splitlines() == ["the same container's log"]
    assert rig("kept_logs").strip() == "[]"


def test_saved_logs_older_than_two_days_are_dropped(rig):
    rig.logs.mkdir(parents=True)
    old = rig.logs / "gatekeeper-cccccccccccc.log"
    old.write_text("old\n")
    os.utime(old, (time.time() - 3 * 86400,) * 2)
    (rig.fake / "id-gatekeeper").write_text("aaaaaaaaaaaa0123\n")
    (rig.fake / "tslog-gatekeeper").write_text("")
    rig("keep_logs")

    assert [p.name for p in rig.logs.glob("*.log")] == ["gatekeeper-aaaaaaaaaaaa.log"]


def gk(when: str, message: str) -> str:
    return f"{when},000 WARNING gatekeeper.button [-] {message}"


LISTENING = "listening for button presses on 192.0.2.10 (firmware v3)"
STOPPED = "doorbell button listener stopped: Cannot connect to host"


def test_startup_log_keeps_the_state_lines_of_a_container_a_deploy_replaced(rig):
    # Down for days, back during the window, then a deploy recreated Gatekeeper: the new
    # container's log has nothing from before the window (Gatekeeper#247).
    (rig.fake / "id-gatekeeper").write_text("aaaaaaaaaaaa0123\n")
    (rig.fake / "tslog-gatekeeper").write_text("")
    (rig.fake / "log-gatekeeper").write_text(
        gk("2026-12-01 23:14:00", LISTENING)
        + "\n"
        + "2026-12-02 08:00:00,000 INFO gatekeeper.app [-] a visit, not a state line\n"
        + gk("2026-12-04 21:07:00", STOPPED)
        + "\n"
        + gk("2026-12-07 18:58:00", STOPPED)
        + "\n"
        + gk("2026-12-07 19:02:00", STOPPED)
        + "\n"
        + gk("2026-12-07 20:47:00", LISTENING)
        + "\n"
    )
    rig("keep_logs")
    (rig.fake / "id-gatekeeper").write_text("bbbbbbbbbbbb4567\n")
    (rig.fake / "log-gatekeeper").write_text(gk("2026-12-07 22:19:00", LISTENING) + "\n")

    startup = rig("startup_log").splitlines()
    assert startup == [
        gk("2026-12-01 23:14:00", LISTENING),
        gk("2026-12-04 21:07:00", STOPPED),
        gk("2026-12-07 18:58:00", STOPPED),
        gk("2026-12-07 19:02:00", STOPPED),
        gk("2026-12-07 20:47:00", LISTENING),
        gk("2026-12-07 22:19:00", LISTENING),
    ]
    # The report then finds when the outage began, not the window's first retry.
    since = report.log_time("2026-12-07 19:01:00")
    assert report.button_before(startup, since) == [
        gk("2026-12-01 23:14:00", LISTENING),
        gk("2026-12-04 21:07:00", STOPPED),
    ]


def test_startup_log_without_a_replaced_container_is_its_own_state_lines(rig):
    # keep_logs runs before every deploy; a deploy that kept the container adds nothing twice.
    (rig.fake / "id-gatekeeper").write_text("aaaaaaaaaaaa0123\n")
    (rig.fake / "tslog-gatekeeper").write_text("")
    (rig.fake / "log-gatekeeper").write_text(
        gk("2026-12-07 22:19:00", LISTENING) + "\nsomething else\n"
    )
    rig("keep_logs")

    assert rig("startup_log").splitlines() == [gk("2026-12-07 22:19:00", LISTENING)]


def test_startup_log_with_nothing_saved_and_no_state_lines_is_empty(rig):
    (rig.fake / "id-gatekeeper").write_text("aaaaaaaaaaaa0123\n")
    (rig.fake / "log-gatekeeper").write_text("nothing of note\n")

    assert rig("startup_log") == ""
