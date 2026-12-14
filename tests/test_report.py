import datetime
import io
import json
import time

import pytest

from conftest import load_fixture
from gatekeeper import report
from gatekeeper.report import (
    OPENED_FROM_APP,
    Inputs,
    build,
    render_markdown,
    render_text,
    summarize_logs,
)

GATEKEEPER_LOG = load_fixture("report/gatekeeper.log").decode()
FRIGATE_LOG = load_fixture("report/frigate.log").decode()

LOGS = f"### gatekeeper\n{GATEKEEPER_LOG}### frigate\n{FRIGATE_LOG}"

NOW = 1_800_000_000.0
STATS = {
    "detectors": {"onnx": {"inference_speed": 21.5}},
    "cameras": {
        "front_door": {
            "camera_fps": 5.1,
            "process_fps": 5.1,
            "detection_fps": 0.9,
            "skipped_fps": 0.0,
        }
    },
}
HOST = {
    "health": "healthy",
    "started": "2026-10-14T00:30",
    "commit": "5acf45b0",
    "deploys": [],
    "hang_exits": 0,
    "restarts": 0,
    "silent_audio_hours": [],
}


def visit(start, end, event_id=None, **fields):
    return {
        "ts": end,
        "event_id": event_id or f"{start:.6f}-abc",
        "camera": "front_door",
        "trigger": "person",
        "outcome": "completed",
        **fields,
    }


def inputs(**changes) -> Inputs:
    v = visit(
        NOW - 3600,
        NOW - 3570,
        classification="likely_delivery",
        transcript="I have a package for you.",
        response="Thank you.",
    )
    values = dict(
        now=NOW,
        visits=[v],
        window_visits=[v],
        notifications=[{"ts": NOW - 3570, "event_id": v["event_id"], "ok": True, "seconds": 0.8}],
        tracked_since=0.0,
        arrivals=[{"start_time": NOW - 3601}],
        stats=STATS,
        log_text="### gatekeeper\n" + "\n".join(GATEKEEPER_LOG.splitlines()[3:5]) + "\n",
        host=HOST,
        version="0.2.1",
    )
    values.update(changes)
    return Inputs(**values)


def failing(r):
    return {c["name"]: c["problem"] for c in r["checks"] if not c["ok"]}


def test_logs_are_grouped_by_kind_without_the_known_noise():
    logs = summarize_logs(LOGS)

    gk, frigate = logs["sources"]["gatekeeper"], logs["sources"]["frigate"]
    assert (gk["errors"], gk["warnings"]) == (2, 1)
    assert (frigate["errors"], frigate["warnings"]) == (2, 1)
    assert logs["ignored"] == 3  # HF Hub, torch's UserWarning, Frigate's hwaccel advice

    # The same error with different addresses is one kind.
    assert len([k for k in frigate["top"] if k["level"] == "ERROR"]) == 1
    assert frigate["top"][0]["count"] == 2
    assert frigate["top"][0]["first"] == "2026-10-13 19:35:01"


def test_a_traceback_belongs_to_the_error_line_before_it():
    kinds = summarize_logs(LOGS)["sources"]["gatekeeper"]["top"]

    error = next(k for k in kinds if k["level"] == "ERROR")
    assert error["message"] == "transcription error"
    assert error["exception"] == "RuntimeError: CUDA failed with error out of memory"
    assert "audio.py" in error["where"]

    # The health server's traceback has no log line of its own.
    traceback = next(k for k in kinds if k["level"] == "TRACEBACK")
    assert traceback["exception"] == "BrokenPipeError: [Errno 32] Broken pipe"
    assert "health.py" in traceback["where"]


def test_a_watchdog_exit_and_the_restart_it_causes_are_one_hang():
    r = build(inputs(host={**HOST, "hang_exits": 1, "restarts": 1}))
    assert failing(r)["no_hangs"] == "1 hang/restart(s)"

    r = build(inputs(host={**HOST, "hang_exits": 1, "restarts": 2}))  # and a crash
    assert failing(r)["no_hangs"] == "2 hang/restart(s)"


SETTINGS_LOG = """\
### gatekeeper
2026-10-01 09:00:00,000 INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting: camera=front_door
2026-10-01 10:00:00,000 INFO    gatekeeper.settings_page [-] web: settings saved \
(threat_levels, emergency_buttons); restarting to use them
2026-10-01 10:00:01,000 INFO    gatekeeper.health [-] restarting to use the settings page's settings
2026-10-01 10:00:30,000 INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting: camera=front_door
2026-10-01 10:00:30,000 INFO    gatekeeper.app [-] from the settings page: threat_levels, \
emergency_buttons
2026-10-01 11:00:00,000 INFO    gatekeeper.settings_page [-] web: settings saved \
(threat_levels); restarting to use them
2026-10-01 11:00:01,000 INFO    gatekeeper.health [-] restarting to use the settings page's settings
2026-10-01 11:00:30,000 INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting: camera=front_door
2026-10-01 11:00:30,000 INFO    gatekeeper.app [-] from the settings page: threat_levels, \
emergency_buttons
"""


def test_the_settings_page_restarts_on_purpose_are_not_hangs():
    r = build(inputs(log_text=SETTINGS_LOG, host={**HOST, "restarts": 2}))

    assert "no_hangs" not in failing(r)
    assert r["web_app"]["settings_page"] == {
        "saved": 2,
        "changed": ["threat_levels", "emergency_buttons"],
        "forgotten": 0,
        "restarts": 2,
        "in_use": ["threat_levels", "emergency_buttons"],
    }
    assert r["hangs"]["settings_page_restarts"] == 2
    assert (
        "Settings page: saved 2 time(s) (threat_levels, emergency_buttons); restarted "
        "Gatekeeper 2 time(s) (on purpose); in use at the last start: threat_levels, "
        "emergency_buttons"
    ) in render_text(r)

    # A restart beyond the page's still counts.
    r = build(inputs(log_text=SETTINGS_LOG, host={**HOST, "restarts": 3}))
    assert failing(r)["no_hangs"] == "1 hang/restart(s)"


def test_settings_forgotten_and_a_start_with_nothing_from_the_page():
    log = SETTINGS_LOG + (
        "2026-10-01 12:00:00,000 INFO    gatekeeper.settings_page [-] web: the settings "
        "page's settings forgotten; restarting\n"
        "2026-10-01 12:00:01,000 INFO    gatekeeper.health [-] restarting to use the "
        "settings page's settings\n"
        "2026-10-01 12:00:30,000 INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting: x\n"
    )
    page = build(inputs(log_text=log, host={**HOST, "restarts": 3}))["web_app"]["settings_page"]

    assert (page["forgotten"], page["restarts"], page["in_use"]) == (1, 3, [])
    # Not used at all: nothing said.
    r = build(inputs())
    assert "settings_page" not in r["web_app"]
    assert "Settings page" not in render_text(r)


def test_a_stall_says_where_its_stuck():
    lines = [
        "2026-10-30 12:22:29,001 CRITICAL gatekeeper.own_perception [-] own perception "
        "stalled: its look loop hasn't passed for 60 s; it's at:",
        '  File "/usr/lib/python3.12/threading.py", line 1030, in _bootstrap',
        "    self._bootstrap_inner()",
        '  File "/app/src/gatekeeper/own_perception.py", line 560, in look_forever',
        "    boxes = self._detector(image)",
        "2026-10-30 12:23:29,001 CRITICAL gatekeeper.health [-] internal hang for 60 s: "
        "['own perception stalled']; exiting; the threads:",
        "-- MainThread",
        '  File "/app/src/gatekeeper/app.py", line 300, in run',
        "    stop.wait()",
        "-- own-perception",
        '  File "/app/src/gatekeeper/own_perception.py", line 560, in look_forever',
        "    boxes = self._detector(image)",
        "2026-10-30 12:23:30,001 INFO    gatekeeper.app [-] stopping",
    ]
    r = build(inputs(log_text="### gatekeeper\n" + "\n".join(lines) + "\n"))

    stall, hang = r["logs"]["sources"]["gatekeeper"]["top"]
    assert stall["where"] == (
        'File "/app/src/gatekeeper/own_perception.py", line 560, in look_forever'
    )
    assert hang["where"] == (
        'MainThread: File "/app/src/gatekeeper/app.py", line 300, in run; '
        'own-perception: File "/app/src/gatekeeper/own_perception.py", line 560, '
        "in look_forever"
    )
    assert 'it\'s at: → File "/app/src/gatekeeper/own_perception.py"' in render_markdown(r)


FATAL_LOG = """\
2026-10-01 10:00:00,000 INFO    gatekeeper.app [-] own perception reading the sub stream
Fatal Python error: Segmentation fault

Thread 0x00007f0a1c7fe640 (most recent call first):
  File "/usr/local/lib/python3.11/threading.py", line 324 in wait
  File "/app/src/gatekeeper/own_service.py", line 88 in latest_frame

Current thread 0x00007f0a2d1ff640 (most recent call first):
  File "/app/src/gatekeeper/own_perception.py", line 547 in look_forever
  File "/usr/local/lib/python3.11/threading.py", line 975 in run
  ...

Extension modules: numpy.core._multiarray_umath, av._core (total: 2)
2026-10-01 10:00:09,000 INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting: camera=front_door
"""


def test_a_native_crash_is_a_critical_error_where_the_current_thread_was():
    events = report.log_events(FATAL_LOG.splitlines())

    assert len(events) == 1
    crash = events[0]
    assert crash["level"] == "CRITICAL"
    assert crash["message"] == "Fatal Python error: Segmentation fault"
    assert crash["where"].endswith('own_perception.py", line 547 in look_forever')
    assert crash["level"] in report.ERROR_LEVELS
    # faulthandler's lines have no time: the crash came right after the last logged line.
    assert crash["time"] == "2026-10-01 10:00:00"


def test_a_traceback_or_crash_on_its_own_gets_the_time_of_the_line_before_it():
    log = (
        "### gatekeeper\n"
        "2026-10-01 09:00:00,000 INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting\n"
        "Traceback (most recent call last):\n"
        '  File "/app/src/gatekeeper/app.py", line 744, in main\n'
        "TypeError: serve() got an unexpected keyword argument 'x'\n"
        "2026-10-01 09:00:30,000 INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting\n"
        "Traceback (most recent call last):\n"
        '  File "/app/src/gatekeeper/app.py", line 744, in main\n'
        "TypeError: serve() got an unexpected keyword argument 'x'\n" + FATAL_LOG
    )
    top = report.summarize_logs(log)["sources"]["gatekeeper"]["top"]

    crash = next(g for g in top if g["level"] == "CRITICAL")
    assert (crash["first"], crash["last"]) == ("2026-10-01 10:00:00",) * 2
    traceback = next(g for g in top if g["level"] == "TRACEBACK")
    assert traceback["count"] == 2
    assert (traceback["first"], traceback["last"]) == (
        "2026-10-01 09:00:00",
        "2026-10-01 09:00:30",
    )
    # Before any line with a time, there's none to give.
    alone = report.log_events(["Traceback (most recent call last):", "  File x", "OSError: y"])
    assert alone[0]["time"] == ""


def test_whisper_model_device_and_transcription_times():
    info = report.whisper_info(GATEKEEPER_LOG.splitlines())

    assert (info["model"], info["device"], info["compute_type"]) == (
        "large-v3-turbo",
        "cuda",
        "int8_float16",
    )
    assert info["transcriptions"] == 1
    assert info["median_seconds"] == 1.82


def test_a_whisper_gpu_fallback_fails_its_check():
    lines = [
        "2026-10-13 19:33:31,255 INFO    gatekeeper.audio [-] loading Whisper model: "
        "large-v3-turbo on cuda (int8_float16)",
        "2026-10-13 19:33:40,000 ERROR   gatekeeper.audio [-] Whisper couldn't run on the "
        "GPU; using the CPU",
    ]
    r = build(inputs(log_text="### whisper\n" + "\n".join(lines) + "\n"))

    assert r["whisper"]["device"] == "cpu"
    assert failing(r)["whisper_device"] == "Whisper fell back to the CPU"


def test_a_good_day_is_all_clear():
    r = build(inputs())

    assert failing(r) == {}
    assert render_text(r).startswith("Gatekeeper daily report: all clear\n")
    assert "Whisper: large-v3-turbo on cuda, 1 answers, median 1.8 s" in render_text(r)
    assert "Frigate: onnx 22 ms, camera 5.1 fps" in render_text(r)
    assert r["visits"][0]["transcript"] == "I have a package for you."
    assert r["notifications"] == {
        "tracked": 1,
        "notified": 1,
        "unnotified": [],
        "slowest_seconds": 0.8,
        "failed_attempts": 0,
        "backends": {},
    }


def test_the_notified_line_gives_each_backend():
    # ntfy and the app's notifications (web push) each log an attempt per visit.
    a, b = visit(NOW - 3600, NOW - 3570), visit(NOW - 1800, NOW - 1770)
    sent = [
        {
            "ts": NOW - 3569,
            "event_id": a["event_id"],
            "backend": "ntfy",
            "ok": True,
            "seconds": 0.3,
        },
        {
            "ts": NOW - 3569,
            "event_id": a["event_id"],
            "backend": "web push",
            "ok": True,
            "seconds": 0.6,
        },
        {
            "ts": NOW - 1769,
            "event_id": b["event_id"],
            "backend": "ntfy",
            "ok": True,
            "seconds": 0.2,
        },
        {
            "ts": NOW - 1769,
            "event_id": b["event_id"],
            "backend": "web push",
            "ok": False,
            "seconds": 10.2,
            "error": "fcm.googleapis.com: HTTP Error 403",
        },
        {
            "ts": NOW - 900,
            "event_id": "1.5-entered",
            "backend": "web push",
            "ok": True,
            "seconds": 0.4,
        },  # a quiet one (went inside): not a visit
    ]
    r = build(inputs(visits=[a, b], window_visits=[a, b], notifications=sent))
    assert r["notifications"]["backends"] == {
        "ntfy": {"sent": 2, "failed": 0},
        "web push": {"sent": 1, "failed": 1},
    }
    assert r["notifications"]["notified"] == 2 and failing(r) == {}
    assert "Notified: 2/2, slowest 0.60 s (ntfy 2, web push 1, 1 failed)" in render_text(r)

    # Nobody turned the app's notifications on: only ntfy, which says so.
    ntfy_only = [n for n in sent if n["backend"] == "ntfy"]
    r = build(inputs(visits=[a, b], window_visits=[a, b], notifications=ntfy_only))
    assert "Notified: 2/2, slowest 0.30 s (ntfy 2)" in render_text(r)


def test_the_deploys_line_names_the_pull_requests_each_deploy_took():
    # Several merges a minute apart go live in one deploy, named after the last of them:
    # the line names them all, so an image bump that rode along is seen live.
    deploys = [
        {"to": "a1e506a60187", "result": "deployed", "prs": [206]},
        {"to": "77b6dfb3e9c9", "result": "deployed", "prs": [207, 208, 209, 176, 179]},
        {"to": "972f47f685b0", "result": "moved", "prs": []},
        {"to": "0eb0ad5a4355", "result": "deployed"},  # written before deploy.sh kept prs
    ]
    r = build(inputs(host={**HOST, "deploys": deploys}))
    assert (
        "Deploys: a1e506a deployed (#206), 77b6dfb deployed (#207, #208, #209, #176, #179), "
        "972f47f moved, 0eb0ad5 deployed"
    ) in render_text(r)
    assert r["deploys"][1]["prs"] == [207, 208, 209, 176, 179]


def test_problems_fail_their_checks_and_make_the_title():
    late = visit(NOW - 600, NOW - 590)
    r = build(
        inputs(
            visits=[late],
            window_visits=[late],
            notifications=[{"ts": NOW - 500, "event_id": "other", "ok": True, "seconds": 3.5}],
            arrivals=[{"start_time": NOW - 7200}],
            stats={
                "detectors": {"cpu": {"inference_speed": 140.0}},
                "cameras": {"front_door": {"camera_fps": 0.0, "skipped_fps": 0.0}},
            },
            log_text=LOGS,
            host={
                **HOST,
                "silent_audio_hours": ["Mon 22:00"],
                "restarts": 1,
                "deploys": [{"to": "abcdef12", "result": "rolled-back"}],
            },
        )
    )

    assert failing(r) == {
        "arrivals_greeted": "1 porch arrival(s) not greeted",
        "visits_notified": "1 visit(s) not notified",
        "notify_speed": "slowest notification 3.5 s",
        "no_hangs": "1 hang/restart(s)",
        "recording_audio": "no recording audio in 1 hour(s)",
        "gatekeeper_log_errors": "2 error(s) in Gatekeeper's log",
        "camera_frames": "camera at 0.0 fps",
        "detector_speed": "cpu detector at 140 ms",
        "deploys": "1 failed deploy(s)",
    }
    assert render_text(r).startswith(
        "Gatekeeper daily report: 1 porch arrival(s) not greeted; 1 visit(s) not notified;"
    )
    assert "gatekeeper log: 2 error(s), e.g. BrokenPipeError" in render_text(r)


def test_logs_that_start_after_a_deploy_say_so():
    recreated = report.datetime.datetime.fromtimestamp(NOW - 600, report.datetime.UTC)
    host = {
        **HOST,
        "created": {
            "gatekeeper": recreated.strftime("%Y-%m-%dT%H:%M:%S.123456789Z"),
            "frigate": "2026-01-01T00:00:00Z",  # before the window: its log covers the day
        },
    }
    r = build(inputs(host=host))

    assert r["logs"]["since"] == {"gatekeeper": report.local(NOW - 600)}
    assert (
        f"Logs only since the container was recreated: gatekeeper from {report.local(NOW - 600)}"
    ) in render_text(r)
    assert "Logs only since" not in render_text(build(inputs()))
    assert build(inputs(host={**HOST, "created": {"frigate": ""}}))["logs"]["since"] == {}


def test_logs_kept_across_a_deploy_say_so_instead():
    recreated = report.datetime.datetime.fromtimestamp(NOW - 600, report.datetime.UTC)
    host = {
        **HOST,
        "created": {"gatekeeper": recreated.strftime("%Y-%m-%dT%H:%M:%S")},
        "kept_logs": ["gatekeeper"],
    }
    r = build(
        inputs(
            host=host,
            arrivals=[{"id": "1-early", "start_time": NOW - 7200, "end_time": NOW - 7190}],
        )
    )

    assert r["logs"]["since"] == {}
    assert r["logs"]["kept"] == {"gatekeeper": report.local(NOW - 600)}
    text = render_text(r)
    assert "Logs only since" not in text
    assert f"Logs kept across the deploy: gatekeeper (recreated {report.local(NOW - 600)})" in text
    # The log before the deploy is there, so a missed arrival then isn't blamed on it.
    assert r["arrivals"]["why"][0]["gatekeeper"] is None


def test_detection_that_drops_frames_fails():
    stats = {"detectors": {}, "cameras": {"front_door": {"camera_fps": 5.0, "skipped_fps": 2.0}}}
    assert failing(build(inputs(stats=stats)))["detection_keeps_up"] == (
        "detection skips 2.0 of 5.0 fps"
    )


def frigate_errors(times: list[float]) -> str:
    """Frigate error lines at these times (seconds after 03:00:00)."""
    lines = []
    for t in times:
        at = datetime.datetime(2026, 1, 4, 3) + datetime.timedelta(seconds=t)
        lines.append(
            f"2026-01-04 09:00:00.000000000  [{at:%Y-%m-%d %H:%M:%S}] frigate.video"
            "                  ERROR   : front_door: Unable to read frames from ffmpeg process.\n"
        )
    return "### frigate\n" + "".join(lines)


def test_a_camera_dropout_is_fine_but_frigate_failing_all_day_is_not():
    dropout = "### frigate\n" + FRIGATE_LOG
    assert "frigate_log_errors" not in failing(build(inputs(log_text=dropout)))

    # An outage: the record watchdog every 20 s, for longer than a dropout.
    outage = frigate_errors([20.0 * n for n in range(report.FRIGATE_ERRORS + 1)])
    assert failing(build(inputs(log_text=outage)))["frigate_log_errors"] == (
        f"{report.FRIGATE_ERRORS + 1} error(s) in Frigate's log"
    )


def test_a_camera_restart_is_one_dropout_however_many_lines():
    # A doorbell restarting for its scheduled maintenance: about 56 lines in 42 s.
    restart = frigate_errors([i * 42 / 55 for i in range(56)])
    r = build(inputs(log_text=restart))
    assert "frigate_log_errors" not in failing(r)
    assert r["logs"]["sources"]["frigate"]["dropouts"] == 1
    assert any(
        line.startswith("frigate log: 56 error(s) (1 camera dropout(s)), e.g.")
        for line in report.summary_lines(r)
    )


def test_lone_frigate_errors_arent_dropouts():
    # "MQTT disconnected" at three deploys, hours apart: lines, not camera dropouts.
    r = build(inputs(log_text=frigate_errors([0.0, 3600.0, 7200.0])))
    assert "frigate_log_errors" not in failing(r)
    assert not r["logs"]["sources"]["frigate"].get("dropouts")


def test_many_dropouts_fail_even_when_short():
    hour = 3600.0
    times = [h * hour + s for h in range(report.MAX_DROPOUTS + 1) for s in range(0, 20, 2)]
    r = build(inputs(log_text=frigate_errors(times)))
    assert failing(r)["frigate_log_errors"] == (
        f"{len(times)} error(s) in Frigate's log, {report.MAX_DROPOUTS + 1} camera dropouts"
    )


@pytest.mark.parametrize(("device", "ok"), [("cpu", True), ("cuda", False)])
def test_transcription_speed_is_held_to_the_device(device, ok):
    log = (
        f"### gatekeeper\n2026-10-13 19:33:31,255 INFO    gatekeeper.audio [-] loading "
        f"Whisper model: base.en on {device} (int8)\n"
        "2026-10-13 19:46:39,352 INFO    gatekeeper.audio [-] transcribed 12.0 s of audio "
        "in 5.00 s\n"
    )
    assert ("transcription_speed" not in failing(build(inputs(log_text=log)))) == ok


def test_no_frigate_api_is_a_failed_check():
    r = build(inputs(arrivals=None, stats=None))
    assert failing(r) == {"frigate_api": "Frigate's API didn't answer"}
    assert r["frigate"] is None


def test_markdown_lists_checks_visits_and_logs():
    v = visit(NOW - 3600, NOW - 3570, transcript="a | b")
    md = render_markdown(
        json.loads(json.dumps(build(inputs(visits=[v], window_visits=[v], log_text=LOGS))))
    )

    assert md.startswith("# Gatekeeper daily report: ")
    assert "| gatekeeper_log_errors | **2 error(s) in Gatekeeper's log** |" in md
    assert "a \\| b" in md
    assert "`RuntimeError: CUDA failed with error out of memory`" in md
    assert "Known harmless lines ignored: 3." in md


def test_render_reads_a_report_from_stdin(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(build(inputs()))))
    assert report.main(["--render", "text"]) == 0
    assert capsys.readouterr().out.startswith("Gatekeeper daily report: all clear\n")


def test_collect_reads_the_logs_and_asks_frigate(settings):
    now = time.time()
    with open(settings.event_log_file, "w", encoding="utf-8") as f:
        f.write(json.dumps(visit(now - 100, now - 60)) + "\n")
        f.write(json.dumps(visit(now - 90000, now - 89990)) + "\n")  # before the window
    with open(settings.notification_log_file, "w", encoding="utf-8") as f:
        f.write(
            json.dumps(
                {"ts": now - 60, "event_id": f"{now - 100:.6f}-abc", "ok": True, "seconds": 0.2}
            )
            + "\n"
        )
    asked = []

    def fetch(url):
        asked.append(url)
        return STATS if url.endswith("/api/stats") else [{"start_time": now - 99}]

    r = build(report.collect(settings, HOST, "", now, fetch=fetch))

    assert r["counts"]["visits"] == 1
    assert r["arrivals"] == {
        "total": 1,
        "by": "Frigate",
        "since": None,
        "missed": [],
        "why": [],
        "merged": [],
    }
    assert failing(r) == {}
    assert "labels=person" in asked[0] and asked[1].endswith("/api/stats")


def test_reply_times_and_how_listening_ended():
    answered = [
        visit(NOW - 3600 + k, NOW - 3500 + k, endpoint="answered", reply_latency=s)
        for k, s in enumerate((1.6, 1.9, 2.2))
    ]
    lost = visit(NOW - 1000, NOW - 990, endpoint="tap_lost")
    visits = [*answered, lost]
    r = build(inputs(visits=visits, window_visits=visits))

    assert r["replies"] == {
        "count": 3,
        "endpoints": {"answered": 3, "tap_lost": 1},
        "conversations": {},
        "tap_down_turns": 0,
        "median_seconds": 1.9,
        "p90_seconds": 2.2,
        "max_seconds": 2.2,
    }
    assert "reply_speed" not in failing(r)
    assert failing(r)["audio_tap"] == "the audio tap was lost during 1 visit(s)"
    text = render_text(r)
    assert "Replies: 3, median 1.9 s after the answer (p90 2.2 s" in text
    assert "Listening ended: answered 3, tap_lost 1" in text
    assert "| answered | 1.6 |" in render_markdown(r)


def test_slow_replies_fail_on_the_gpu():
    slow = visit(NOW - 3600, NOW - 3500, endpoint="answered", reply_latency=4.0)
    r = build(inputs(visits=[slow], window_visits=[slow]))
    assert failing(r)["reply_speed"] == "replies p90 4.0 s after the answer"


def test_visits_without_the_engine_have_no_reply_checks():
    r = build(inputs())
    assert r["replies"] == {"count": 0, "endpoints": {}, "conversations": {}, "tap_down_turns": 0}
    assert not {"reply_speed", "audio_tap"} & {c["name"] for c in r["checks"]}


def test_turns_recorded_while_the_audio_tap_was_down_fail_the_audio_tap_check():
    visits = [visit(NOW - 3600 + 600 * k, NOW - 3500 + 600 * k, endpoint="window") for k in (0, 1)]
    down = (
        "2026-10-13 19:33:31,255 WARNING gatekeeper.interaction [x] "
        "audio tap down; recording a fixed window instead\n"
    )
    log = "### gatekeeper\n" + down * 3
    r = build(inputs(visits=visits, window_visits=visits, log_text=log))

    assert r["replies"]["tap_down_turns"] == 3
    assert failing(r)["audio_tap"] == "the audio tap was down for 3 listening turn(s)"
    assert "Listening ended: window 2 (audio tap down for 3 turn(s))" in render_text(r)


def test_fixed_windows_without_a_tap_configured_pass_the_audio_tap_check():
    visits = [visit(NOW - 3600, NOW - 3500, endpoint="window")]
    r = build(inputs(visits=visits, window_visits=visits))
    assert "audio_tap" not in failing(r)


def test_tailored_conversations_and_made_up_answers_are_counted():
    civic = visit(NOW - 3600, NOW - 3500, classification="civic", flow="civic")
    officer = visit(
        NOW - 2000, NOW - 1900, classification="law_enforcement", flow="law_enforcement"
    )
    log = (
        "### gatekeeper\n"
        "2026-10-13 19:33:31,255 INFO    gatekeeper.audio [-] loading Whisper model: "
        "large-v3-turbo on cuda (int8_float16)\n"
        "2026-10-13 19:46:39,352 INFO    gatekeeper.interaction [1.0-abc] ignoring 'Thanks for "
        "watching!': no speech where Whisper heard it (made up from noise)\n"
    )
    r = build(inputs(visits=[civic, officer], window_visits=[civic, officer], log_text=log))

    assert r["replies"]["conversations"] == {"civic": 1, "law_enforcement": 1}
    assert r["whisper"]["made_up_ignored"] == 1
    text = render_text(r)
    assert "Conversations: civic 1, law_enforcement 1" in text
    assert "Whisper: large-v3-turbo on cuda, no answers, 1 made-up answer(s) ignored" in text


def test_the_household_coming_back_is_counted_too():
    leaving = visit(NOW - 1800, NOW - 1797, outcome="left")
    back = visit(NOW - 1750, NOW - 1748, outcome="returned")
    r = build(inputs(visits=[leaving, back], window_visits=[leaving, back], notifications=[]))
    assert "visits_notified" not in failing(r)
    assert (r["counts"]["visits"], r["counts"]["left_by_door"], r["counts"]["returned"]) == (
        0,
        1,
        1,
    )
    assert "1 came out of the door and left, 1 came back soon after" in render_text(r)


def test_people_leaving_by_the_door_are_counted_not_expected_to_be_notified():
    greeted = visit(NOW - 3600, NOW - 3570, classification="likely_delivery")
    leaving = visit(NOW - 1800, NOW - 1797, outcome="left")
    r = build(
        inputs(
            visits=[greeted, leaving],
            window_visits=[greeted, leaving],
            arrivals=[{"start_time": NOW - 3601}, {"start_time": NOW - 1800}],
            notifications=[
                {"ts": NOW - 3570, "event_id": greeted["event_id"], "ok": True, "seconds": 0.8}
            ],
        )
    )
    assert failing(r) == {}  # both arrivals covered; only the greeted visit notified
    assert r["counts"]["visits"] == 1 and r["counts"]["left_by_door"] == 1
    assert r["counts"]["classifications"] == {"likely_delivery": 1}
    assert len(r["visits"]) == 2  # the reviewer still sees both
    assert (
        "not greeted 0; 1 came out of the door and left (not greeted, on purpose)" in render_text(r)
    )


def test_where_whisper_spends_its_time():
    log = (
        "### gatekeeper\n"
        "2026-10-14 10:00:00,000 INFO    gatekeeper.audio [-] loading Whisper model: "
        "large-v3-turbo on cuda (int8_float16)\n"
        "2026-10-14 10:01:00,000 INFO    gatekeeper.audio [a] transcribed 9.4 s of audio in "
        "1.84 s (features 0.31 s, model 1.53 s; load 2.4)\n"
        "2026-10-14 10:02:00,000 INFO    gatekeeper.audio [b] transcribed 5.0 s of audio in "
        "1.10 s (features 0.08 s, model 1.02 s; load 0.6)\n"
        "2026-10-14 10:03:00,000 INFO    gatekeeper.audio [c] transcribed 4.0 s of audio in "
        "1.05 s\n"  # before the split was logged
    )
    w = build(inputs(log_text=log))["whisper"]
    assert w["transcriptions"] == 3
    assert (w["median_model_seconds"], w["median_features_seconds"], w["median_load"]) == (
        1.02,
        0.08,
        0.6,
    )
    text = render_text(build(inputs(log_text=log)))
    assert "median 1.1 s (p90 1.8 s; model 1.0 s, features 0.1 s, CPU load 0.6)" in text


def test_the_slowest_answers_waits_on_the_disk():
    log = (
        "### gatekeeper\n"
        "2026-11-06 10:00:00,000 INFO    gatekeeper.audio [-] loading Whisper model: "
        "large-v3-turbo on cuda (int8_float16)\n"
        "2026-11-06 14:30:35,000 INFO    gatekeeper.audio [a] transcribed 10.5 s of audio in "
        "5.46 s (features 3.27 s, model 2.19 s; load 1.1; disk waits 812, swap-ins 3104)\n"
        "2026-11-06 17:50:41,000 INFO    gatekeeper.audio [b] transcribed 6.0 s of audio in "
        "1.20 s (features 0.12 s, model 1.08 s; load 0.4; disk waits 3, swap-ins 0)\n"
    )
    w = build(inputs(log_text=log))["whisper"]
    assert w["slowest_disk"] == {"disk_waits": 812, "swap_ins": 3104}
    assert (
        "; the slowest waited on the disk 812 times, 3104 pages from swap)"
        in render_text(build(inputs(log_text=log)))
    )
    # Lines from before it was counted: nothing said about the disk.
    old = log.replace("; disk waits 812, swap-ins 3104", "").replace(
        "; disk waits 3, swap-ins 0", ""
    )
    assert "slowest_disk" not in build(inputs(log_text=old))["whisper"]
    assert "on the disk" not in render_text(build(inputs(log_text=old)))


def test_the_hosts_memory_when_the_report_ran():
    memory = {"total": 6876, "available": 2962, "swap_total": 4095, "swap_used": 2979}
    r = build(inputs(memory=memory))
    assert r["host_memory"] == memory
    assert (
        "Host memory, when the report ran: 2.9 of 6.7 GB available; swap 2.9 of 4.0 GB in use"
        in render_text(r)
    )
    assert "Host memory" not in render_text(build(inputs()))  # no /proc, or an older report


def test_opening_the_app_from_the_home_screen_is_counted():
    from gatekeeper import web

    assert OPENED_FROM_APP == web.OPENED_FROM_APP  # the line web.py logs
    log = (
        "### gatekeeper\n"
        f"2026-11-07 08:00:00,000 INFO    gatekeeper.web [-] {web.OPENED_FROM_APP}\n"
        f"2026-11-07 18:30:00,000 INFO    gatekeeper.web [-] {web.OPENED_FROM_APP}\n"
    )
    r = build(inputs(log_text=log))
    assert r["web_app"] == {"opened": 2}
    assert "Web app: opened from the home screen 2 time(s)" in render_text(r)
    # Not opened (or not installed): nothing said.
    assert "Web app" not in render_text(build(inputs()))


def test_silent_turns_not_transcribed_are_counted():
    log = (
        "### gatekeeper\n"
        "2026-10-14 10:00:00,000 INFO    gatekeeper.audio [-] loading Whisper model: "
        "large-v3-turbo on cuda (int8_float16)\n"
        "2026-10-14 14:30:28,000 INFO    gatekeeper.interaction [a] no speech: not transcribed\n"
        "2026-10-14 14:30:40,000 INFO    gatekeeper.interaction [a] no speech: not transcribed\n"
    )
    r = build(inputs(log_text=log))
    assert r["whisper"]["silent_turns_skipped"] == 2
    assert "no answers, 2 silent turn(s) not transcribed" in render_text(r)


def test_quick_replies_are_counted_apart_from_visits():
    greeted = visit(NOW - 3600, NOW - 3570, classification="cooperative_other")
    said = visit(
        NOW - 3600,
        NOW - 3520,
        event_id=greeted["event_id"],
        outcome="quick_reply",
        trigger="quick_reply",
        details={"reply": "coming", "result": "said", "after_seconds": 41.0, "present": True},
    )
    failed = visit(
        NOW - 3600,
        NOW - 3510,
        event_id=greeted["event_id"],
        outcome="quick_reply",
        trigger="quick_reply",
        details={"reply": "later", "result": "failed", "after_seconds": 51.0, "present": False},
    )
    r = build(inputs(visits=[greeted, said, failed], window_visits=[greeted, said, failed]))
    assert r["counts"]["visits"] == 1
    assert r["quick_replies"] == {
        "count": 2,
        "replies": {"coming": 1, "later": 1},
        "results": {"said": 1, "failed": 1},
        "nobody_there": 1,
        "median_after_seconds": 41.0,
    }
    assert failing(r)["quick_replies"] == "1 quick reply(ies) couldn't be said"
    assert (
        "Quick replies: 2 (coming 1, later 1; said 1, failed 1), 41 s after the notification "
        "(median), 1 with nobody there" in render_text(r)
    )


def test_the_time_from_someone_leaving_to_the_next_arrival_is_listed():
    # For tuning RETURN_WINDOW_SECONDS: back after 31 s (not greeted), after 121 s
    # (greeted: just outside 2 minutes), and someone 40 minutes later (not listed).
    visits = [
        visit(NOW - 9000, NOW - 8997, outcome="left"),
        visit(NOW - 8969, NOW - 8967, outcome="returned"),
        visit(NOW - 6000, NOW - 5997, outcome="left"),
        visit(NOW - 5950, NOW - 5920, trigger="button", classification="no_response"),
        visit(NOW - 5879, NOW - 5845, classification="no_response"),
        visit(NOW - 4000, NOW - 3997, outcome="left"),
        visit(NOW - 1600, NOW - 1570, classification="likely_delivery"),
    ]
    r = build(inputs(visits=visits, window_visits=visits))
    assert r["counts"]["return_gaps"] == [
        {"seconds": 31, "greeted": False},
        {"seconds": 121, "greeted": True},
    ]
    assert (
        "Next arrival after someone left by the door: 31 s (not greeted), 121 s (greeted)"
        in render_text(r)
    )


def test_return_gaps_skip_someone_stepping_out_and_count_the_household_not_greeted():
    # Someone who came out of the door and went back in isn't the next arrival: the
    # one after them is (greeted, 600 s). Someone recognized before their greeting
    # wasn't greeted; someone recognized during it was.
    visits = [
        visit(NOW - 9000, NOW - 8997, outcome="left"),
        visit(NOW - 8700, NOW - 8690, outcome="stepped_out"),
        visit(NOW - 8400, NOW - 8370, classification="no_response"),
        visit(NOW - 6000, NOW - 5997, outcome="left"),
        visit(NOW - 5700, NOW - 5690, outcome="household", details={"greeted": False}),
        visit(NOW - 4000, NOW - 3997, outcome="left"),
        visit(NOW - 3900, NOW - 3880, outcome="household", details={"greeted": True}),
    ]
    r = build(inputs(visits=visits, window_visits=visits))
    assert r["counts"]["return_gaps"] == [
        {"seconds": 600, "greeted": True},
        {"seconds": 300, "greeted": False},
        {"seconds": 100, "greeted": True},
    ]


def test_packages_and_the_doorstep_checks_are_reported():
    greeted = visit(NOW - 3600, NOW - 3570, classification="likely_delivery")
    left = visit(
        NOW - 3600,
        NOW - 3540,
        event_id="package-%.3f" % (NOW - 3600),
        outcome="package_delivered",
        trigger="package",
        details={"box": [448, 400, 512, 464], "score": 0.81, "since": NOW - 3600},
    )
    log = (
        "### gatekeeper\n"
        "2026-10-15 14:06:01,000 INFO    gatekeeper.packages [-] doorstep checked: 2 change(s)\n"
        "2026-10-15 14:06:01,200 INFO    gatekeeper.packages [-] doorstep change at "
        "[448, 400, 512, 464]: package score 0.81 (before 0.08)\n"
        "2026-10-15 14:06:01,400 INFO    gatekeeper.packages [-] doorstep change at "
        "[304, 368, 320, 480]: package score 0.11 (before 0.07)\n"
        "2026-10-15 20:56:01,000 INFO    gatekeeper.packages [-] doorstep not checked yet "
        "(exposure changed 1.80x): trying again in 60 s\n"
        "2026-10-15 21:06:01,000 INFO    gatekeeper.packages [-] doorstep not checked: "
        "the lighting didn't settle (exposure changed 1.80x)\n"
    )
    r = build(inputs(visits=[greeted, left], window_visits=[greeted, left], log_text=log))
    assert r["counts"]["visits"] == 1
    assert r["packages"] == {
        "delivered": 1,
        "picked_up": 0,
        "picked_up_after_hours": [],
        "checked": 1,
        "not_checked": {"lighting": 1},
        "retries": 1,
        "changes": 2,
        "top_scores": [(0.81, 0.08), (0.11, 0.07)],
    }
    assert (
        "Packages: 1 delivered, 0 picked up; doorstep checked 1 time(s) (1 more not: "
        "lighting), 1 retried for the lighting, 2 change(s), highest package score 0.81"
        in render_text(r)
    )


def test_a_package_picked_up_says_how_long_it_had_been_there():
    # Gatekeeper#252: a package kept for days read like one left the same day.
    def taken(since, ts):
        return visit(
            ts,
            ts,
            event_id=f"package-{since:.3f}",
            outcome="package_picked_up",
            trigger="package",
            details={"box": [480, 448, 560, 480], "score": 0.55, "since": since},
        )

    old, recent = taken(NOW - 15 * 86400, NOW - 3600), taken(NOW - 7200, NOW - 1800)
    r = build(inputs(visits=[old, recent], window_visits=[old, recent]))
    assert r["packages"]["picked_up"] == 2
    assert r["packages"]["picked_up_after_hours"] == [359.0, 1.5]
    assert "Packages: 0 delivered, 2 picked up (after 15.0 days, 1.5 h); doorstep" in (
        render_text(r)
    )


def test_visits_where_the_speaker_did_not_connect_fail_a_check():
    failed = visit(NOW - 3600, NOW - 3590, outcome="talkback_failed")
    unavailable = visit(NOW - 2000, NOW - 1990, outcome="talkback_unavailable")
    pressed = visit(NOW - 1000, NOW - 990, outcome="pressed_during_visit", trigger="button")
    visits = [failed, unavailable, pressed]
    r = build(inputs(visits=visits, window_visits=visits))

    assert failing(r)["talkback"] == "2 visit(s) where the doorbell speaker didn't connect"
    # Not answered, so not classified: only the doorbell press is "pressed".
    assert r["counts"]["classifications"] == {"unclassified": 2, "pressed": 1}


def test_the_talkback_check_passes_when_every_visit_was_spoken_to():
    r = build(inputs())
    assert {c["name"]: c["ok"] for c in r["checks"]}["talkback"] is True


def test_ffmpeg_fixing_timestamps_after_a_dropout_is_noise():
    line = (
        "2026-10-14 00:38:00.000000000  [2026-10-13 19:38:00] ffmpeg.front_door.record"
        "       ERROR   : [vost#0:0/copy @ 0x62573f2659c0] Non-monotonic DTS; previous: "
        "439756648, current: 438004960; changing to 439756649. This may result in incorrect "
        "timestamps in the output file."
    )
    crash = (
        "2026-10-14 00:38:00.000000000  [2026-10-13 19:38:00] watchdog.front_door"
        "            ERROR   : Ffmpeg process crashed unexpectedly for front_door."
    )
    logs = summarize_logs(f"### frigate\n{line}\n{line}\n{crash}\n")

    assert logs["ignored"] == 2
    assert logs["sources"]["frigate"]["errors"] == 1  # the dropout itself still shows


def test_the_knock_classifiers_mel_filter_warning_is_noise():
    line = (
        "/usr/local/lib/python3.11/site-packages/transformers/audio_utils.py:576: "
        "UserWarning: At least one mel filter has all zero values. The value for "
        "`num_mel_filters` (128) may be set too high. Or, the value for "
        "`num_frequency_bins` (257) may be set too low."
    )
    logs = summarize_logs(f"### gatekeeper\n{line}\n")

    assert logs["ignored"] == 1
    assert logs["sources"]["gatekeeper"]["warnings"] == 0


def test_the_household_going_in_by_the_door_is_counted_apart():
    went_in = visit(NOW - 1800, NOW - 1790, outcome="entered", classification="no_response")
    r = build(
        inputs(
            visits=[went_in],
            window_visits=[went_in],
            arrivals=[{"start_time": NOW - 1800}],
            notifications=[],
        )
    )
    assert failing(r) == {}  # greeted, and not a visit to notify (it got a quiet one anyway)
    assert (r["counts"]["visits"], r["counts"]["went_inside"]) == (0, 1)
    assert (
        "Went inside without answering: 1 (greeted, then stopped; quiet notification)"
        in render_text(r)
    )


def test_each_arrival_not_greeted_says_what_gatekeeper_did_with_it():
    log = (
        "### gatekeeper\n"
        "2026-10-13 18:01:00,100 INFO    gatekeeper.sessions [-] person event 1.5-short "
        "ended before a visit: 0.4 s in the trigger zone, under the 1 s dwell\n"
    )
    r = build(
        inputs(
            arrivals=[
                {"id": "1.5-short", "start_time": NOW - 7200, "end_time": NOW - 7198.1},
                {"id": "2.5-unknown", "start_time": NOW - 5400, "end_time": None},
                {"id": "3.5-greeted", "start_time": NOW - 3601, "end_time": NOW - 3570},
            ],
            log_text=log,
        )
    )

    assert failing(r) == {"arrivals_greeted": "2 porch arrival(s) not greeted"}
    first, second = r["arrivals"]["why"]
    assert first["seconds"] == 1.9
    assert first["gatekeeper"] == (
        "ended before a visit: 0.4 s in the trigger zone, under the 1 s dwell"
    )
    assert second["seconds"] is None and second["gatekeeper"] is None
    text = render_markdown(r)
    assert f"Not greeted at {first['start']}: Frigate saw them 1.9 s; Gatekeeper: ended" in text
    assert f"Not greeted at {second['start']}: Frigate saw them (still going); " in text
    assert "Gatekeeper: nothing logged" in text


def test_an_arrival_merged_on_purpose_is_not_a_miss():
    # sessions.py takes someone appearing right after a person left by the door (or was
    # recognized) for them: not greeted on purpose. Anything else still fails the check.
    log = (
        "### gatekeeper\n"
        "2026-10-13 18:01:00,100 INFO    gatekeeper.sessions [-] person event 1.5-after "
        "merged into 1.4-own13, who just left by the door\n"
        "2026-10-13 18:02:00,100 INFO    gatekeeper.sessions [-] person event 2.5-kim "
        "merged into 2.4-own20, who was just recognized\n"
        "2026-10-13 18:03:00,100 INFO    gatekeeper.sessions [-] person event 3.5-visit "
        "merged into visit 3.4-own30\n"
    )
    r = build(
        inputs(
            arrivals=[
                {"id": "1.5-after", "start_time": NOW - 7200, "end_time": NOW - 7178.4},
                {"id": "2.5-kim", "start_time": NOW - 6000, "end_time": NOW - 5990},
                {"id": "3.5-visit", "start_time": NOW - 5400, "end_time": NOW - 5390},
            ],
            log_text=log,
        )
    )
    assert failing(r) == {"arrivals_greeted": "1 porch arrival(s) not greeted"}
    assert [m["gatekeeper"] for m in r["arrivals"]["why"]] == ["merged into visit 3.4-own30"]
    assert [m["start"] for m in r["arrivals"]["merged"]] == [
        report.local(NOW - 7200),
        report.local(NOW - 6000),
    ]
    text = render_text(r)
    assert "not greeted 1; 2 taken for someone who had just left or was just recognized" in text
    assert (
        f"Not greeted on purpose at {report.local(NOW - 7200)}: Gatekeeper merged into "
        "1.4-own13, who just left by the door"
    ) in text

    # Only those: the day's one merge is all clear.
    r = build(inputs(arrivals=[{"id": "1.5-after", "start_time": NOW - 7200}], log_text=log))
    assert "arrivals_greeted" not in failing(r)
    assert r["arrivals"]["why"] == [] and len(r["arrivals"]["merged"]) == 1


def test_the_household_recognized_by_face_is_counted_apart():
    before = visit(
        NOW - 3000, NOW - 2998, outcome="household", details={"name": "Alex", "greeted": False}
    )
    during = visit(
        NOW - 2000, NOW - 1990, outcome="household", details={"name": "Sam", "greeted": True}
    )
    log = "### gatekeeper\n" + "".join(
        f"2026-10-13 18:0{k}:00,100 INFO    gatekeeper.face_watch [-] face watch: 9 s, "
        f"30 frame(s), {n} face(s), best match {best}\n"
        for k, (n, best) in enumerate([(4, "0.61"), (0, "0.00"), (2, "0.38")])
    )
    r = build(
        inputs(
            visits=[before, during],
            window_visits=[before, during],
            arrivals=[{"start_time": NOW - 3000}, {"start_time": NOW - 2000}],
            notifications=[],
            log_text=log,
        )
    )
    assert failing(r) == {}
    rec = r["counts"]["recognized"]
    assert (rec["count"], rec["not_greeted"], rec["stopped"]) == (2, 1, 1)
    assert rec["names"] == {"Alex": 1, "Sam": 1}
    assert (rec["watches"], rec["with_faces"], rec["best_scores"]) == (3, 2, [0.61, 0.38])
    assert r["counts"]["visits"] == 0
    assert (
        "Recognized by face: 2 (not greeted 1, stopped during the visit 1): Alex 1, Sam 1; "
        "faces seen on 2 of 3 times someone was on camera" in render_text(r)
    )


def test_face_matches_that_made_no_recognition_are_reported():
    # Alex matched once (one short of FACE_MIN_MATCHES); Sam was recognized after the
    # greeting (no household record); Kim was recognized before it (a record).
    kim = visit(
        NOW - 1000, NOW - 998, outcome="household", details={"name": "Kim", "greeted": False}
    )
    lines = [
        (
            "gatekeeper.face_watch",
            "face watch: 9 s, 30 frame(s), 2 face(s), best match 0.63; Alex x1",
        ),
        ("gatekeeper.sessions", "person event 1800000000.5-sam recognized as Sam"),
        (
            "gatekeeper.face_watch",
            "face watch: 20 s, 80 frame(s), 5 face(s), best match 0.71; Sam x3",
        ),
        ("gatekeeper.sessions", f"person event {kim['event_id']} recognized as Kim"),
        (
            "gatekeeper.face_watch",
            "face watch: 9 s, 30 frame(s), 3 face(s), best match 0.66; Kim x2; Alex x1",
        ),
        ("gatekeeper.face_watch", "face watch: 9 s, 30 frame(s), 1 face(s), best match 0.40"),
    ]
    log = "### gatekeeper\n" + "".join(
        f"2026-10-13 18:0{k}:00,100 INFO    {logger} [-] {message}\n"
        for k, (logger, message) in enumerate(lines)
    )
    r = build(
        inputs(
            visits=[kim],
            window_visits=[kim],
            arrivals=[{"start_time": NOW - 1000}],
            notifications=[],
            log_text=log,
        )
    )
    rec = r["counts"]["recognized"]
    assert rec["count"] == 1
    assert rec["matched"] == {"Alex": 2, "Sam": 1, "Kim": 1}
    assert rec["no_record"] == {"Sam": 1}
    assert (
        "times someone was on camera; matched in watches: Alex 2, Sam 1, Kim 1; recognized "
        "with no household record (after the greeting, or they answered): Sam 1" in render_text(r)
    )


def test_what_was_done_on_the_faces_page_is_reported():
    log = "### gatekeeper\n" + "".join(
        f"2026-10-13 18:0{k}:00,100 INFO    {logger} [-] {message}\n"
        for k, (logger, message) in enumerate(
            [
                ("gatekeeper.face_watch", "capturing faces at the door for 120 s"),
                ("gatekeeper.web", "web: enrolled 6 face(s) for Alex"),
                ("gatekeeper.web", "web: enrolled 2 face(s) for Alex"),
                ("gatekeeper.web", "web: enrolled 4 face(s) for Sam"),
                ("gatekeeper.web", "web: deleted 3 kept face(s)"),
                ("gatekeeper.web", "web: forgot Sam"),
                ("gatekeeper.web", "web: purged every face"),
            ]
        )
    )
    r = build(inputs(log_text=log))
    assert r["counts"]["recognized"]["faces_page"] == {
        "enrolled": {"Alex": 8, "Sam": 4},
        "deleted": 3,
        "forgot": ["Sam"],
        "purged": 1,
        "captures": 1,
    }
    assert (
        "Faces page: enrolled Alex 8, Sam 4; deleted 3 kept face(s); forgot Sam; "
        "purged every face (1x); captured at the door 1 time(s)" in render_text(r)
    )


def test_nothing_done_on_the_faces_page_adds_nothing():
    r = build(inputs())
    assert "faces_page" not in r["counts"]["recognized"]
    assert "Faces page" not in render_text(r)


def stamp(ts: float) -> str:
    """A time as Gatekeeper's log writes it (local time)."""
    return report.datetime.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S") + ",100"


def test_an_arrival_while_gatekeeper_wasnt_listening_says_so():
    log = (
        "### gatekeeper\n"
        f"{stamp(NOW - 7300)} INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting: "
        "camera=front_door zones=porch mqtt=mosquitto:1883 go2rtc=http://go2rtc:1984\n"
        f"{stamp(NOW - 7200)} INFO    gatekeeper.app [-] connected to MQTT rc=Success\n"
        f"{stamp(NOW - 5000)} WARNING gatekeeper.app [-] disconnected from MQTT: "
        "Unspecified error\n"
        f"{stamp(NOW - 4900)} INFO    gatekeeper.app [-] connected to MQTT rc=Success\n"
    )
    recreated = report.datetime.datetime.fromtimestamp(NOW - 7300, report.datetime.UTC)
    r = build(
        inputs(
            arrivals=[
                {"id": "1-before", "start_time": NOW - 7400, "end_time": NOW - 7390},
                {"id": "2-starting", "start_time": NOW - 7250, "end_time": NOW - 7237},
                {"id": "3-up", "start_time": NOW - 6000, "end_time": NOW - 5990},
                {"id": "4-mqtt", "start_time": NOW - 4950, "end_time": NOW - 4940},
                {"id": "5-greeted", "start_time": NOW - 3601, "end_time": NOW - 3570},
            ],
            log_text=log,
            host={**HOST, "created": {"gatekeeper": recreated.strftime("%Y-%m-%dT%H:%M:%S")}},
        )
    )

    assert [m["gatekeeper"] for m in r["arrivals"]["why"]] == [
        "before Gatekeeper's log starts (container recreated)",
        "not listening yet (Gatekeeper starting)",
        None,  # up and listening: a real "nothing logged"
        "not listening (MQTT disconnected)",
    ]
    text = render_markdown(r)
    assert "Gatekeeper: not listening yet (Gatekeeper starting)" in text
    assert "Gatekeeper: nothing logged" in text


def test_an_arrival_after_a_start_that_never_connected_wasnt_listened_for():
    log = (
        "### gatekeeper\n"
        f"{stamp(NOW - 600)} INFO    gatekeeper.app [-] Gatekeeper 0.3.0 starting: camera=x\n"
    )
    r = build(
        inputs(
            arrivals=[{"id": "1-late", "start_time": NOW - 300, "end_time": NOW - 290}],
            log_text=log,
        )
    )
    assert r["arrivals"]["why"][0]["gatekeeper"] == "not listening yet (Gatekeeper starting)"


def test_what_the_audio_check_did_is_reported():
    def at(seconds_ago):
        return report.datetime.datetime.fromtimestamp(NOW - seconds_ago).astimezone().isoformat()

    lines = [
        f"{at(90000)} recordings silent, alerting",  # before the window
        f"{at(7200)} recordings silent, restarting Frigate",
        f"{at(7100)} recordings have audio again",
        f"{at(3600)} recordings silent; a deploy or the report held the lock for 15 min",
    ]
    r = build(inputs(host={**HOST, "audio_check": lines}))

    assert r["recording_audio"]["audio_check"] == {
        "restarted": [report.local(NOW - 7200)],
        "audio_back": 1,
        "alerted": [],
        "lock_busy": 1,
    }
    assert "recording_audio" not in failing(r)
    assert (
        f"Recording audio: OK; audio check restarted Frigate at {report.local(NOW - 7200)} "
        "(audio back 1), lock busy 1 time(s)"
    ) in render_text(r)


def test_an_audio_check_alert_fails_the_recording_audio_check():
    alert = report.datetime.datetime.fromtimestamp(NOW - 600).astimezone().isoformat()
    r = build(inputs(host={**HOST, "audio_check": [f"{alert} recordings silent, alerting"]}))

    assert failing(r)["recording_audio"] == (
        "audio check alerted: restarting Frigate didn't bring the audio back"
    )
    assert f"audio check alerted at {report.local(NOW - 600)}" in render_text(r)


def test_a_silent_hour_the_audio_check_fixed_passes():
    def at(seconds_ago):
        return report.datetime.datetime.fromtimestamp(NOW - seconds_ago).astimezone().isoformat()

    fixed = [
        f"{at(7200)} recordings silent, restarting Frigate",
        f"{at(7100)} recordings have audio again",
    ]
    r = build(inputs(host={**HOST, "silent_audio_hours": ["Mon 22:00"], "audio_check": fixed}))
    assert "recording_audio" not in failing(r)
    assert "Recording audio: missing at Mon 22:00; audio check restarted Frigate" in render_text(r)

    # No restart, a restart that didn't bring the audio back, or too many silent hours: red.
    for host in (
        {"silent_audio_hours": ["Mon 22:00"], "audio_check": []},
        {"silent_audio_hours": ["Mon 22:00"], "audio_check": fixed[:1]},
        {"silent_audio_hours": ["Mon 22:00", "Mon 23:00", "Tue 00:00"], "audio_check": fixed},
    ):
        r = build(inputs(host={**HOST, **host}))
        assert failing(r)["recording_audio"].startswith("no recording audio in ")
    # An alert stays red even with the audio back after an earlier restart.
    alerted = fixed + [f"{at(600)} recordings silent, alerting"]
    r = build(inputs(host={**HOST, "silent_audio_hours": ["Mon 22:00"], "audio_check": alerted}))
    assert "recording_audio" in failing(r)


def test_the_household_stepping_out_is_counted_and_covers_its_arrival():
    out = visit(NOW - 1800, NOW - 1770, outcome="stepped_out")
    r = build(
        inputs(
            visits=[out],
            window_visits=[out],
            arrivals=[{"start_time": NOW - 1800}],
            notifications=[],
        )
    )
    assert failing(r) == {}  # not an arrival "not greeted"
    assert (r["counts"]["visits"], r["counts"]["stepped_out"]) == (0, 1)
    assert "1 came out and went back in (not greeted, on purpose)" in render_text(r)


def own_log(*lines):
    return "### gatekeeper\n" + "".join(
        f"{stamp(ts)} INFO    gatekeeper.{logger} [-] {message}\n" for ts, logger, message in lines
    )


def own_track(start, end, zones):
    return (
        end + 3,
        "own_perception",
        f"own perception: person track {start:.6f}-own1 start={start:.1f} end={end:.1f} "
        f"zones={zones} path=(0.20,0.50)->(0.70,0.90) best=0.88 hits=12",
    )


def test_own_perception_is_compared_with_frigates_arrivals():
    arrivals = [
        {"start_time": NOW - 9000, "end_time": NOW - 8990},  # before it started
        {"start_time": NOW - 5000, "end_time": NOW - 4980},  # seen on the porch
        {"start_time": NOW - 4000, "end_time": NOW - 3990},  # seen, but not on the porch
        {"start_time": NOW - 3000, "end_time": None},  # missed (still going)
    ]
    log = own_log(
        (NOW - 8000, "app", "own perception on (shadow): go2rtc:8554/front_door_sub, zones porch"),
        own_track(NOW - 4997, NOW - 4975, "porch,door"),
        own_track(NOW - 3993, NOW - 3985, "-"),
        own_track(NOW - 3500, NOW - 3490, "porch"),  # Frigate had nobody then
        (
            NOW - 1000,
            "own_perception",
            "own perception stats: 10800 frames in 3600 s, 900 through the detector "
            "(median 190 ms), 0 track(s) now",
        ),
        (
            NOW - 100,
            "own_perception",
            "own perception stats: 7200 frames in 3600 s, 600 through the detector "
            "(median 180 ms on cuda), 0 track(s) now",
        ),
        (
            NOW - 50,
            "own_perception",
            "own perception stats: 0 frames in 3600 s, 0 through the detector "
            "(median 0 ms on cuda), 0 track(s) now",
        ),
    )
    r = build(
        inputs(
            arrivals=arrivals,
            log_text=log,
            trigger_zones=("porch",),
            own_perception="shadow",
            window_visits=[],
            visits=[],
        )
    )
    own = r["own_perception"]
    assert (own["arrivals"], own["seen"], own["tracks"]) == (3, 1, 3)
    assert own["seen_elsewhere"] == [report.local(NOW - 4000)]
    assert own["missed"] == [report.local(NOW - 3000)]
    assert own["extra"] == [report.local(NOW - 3500)]
    assert (own["frames"], own["detected"]) == (18000, 1500)
    # The first line predates the device being logged (the CPU); then two hours on the GPU,
    # one of them with nobody around (the detector didn't run: no median from it).
    assert own["devices"] == [
        {"device": "cpu", "hours": 1.0, "fps": 3.0, "detector_ms": 190},
        {"device": "cuda", "hours": 2.0, "fps": 1.0, "detector_ms": 180},
    ]
    assert own["device"] == "cuda"
    assert "own_perception" not in failing(r)
    assert (
        f"Own perception (shadow, since {report.local(NOW - 8000)}): saw 1 of 3 of Frigate's "
        f"porch arrivals in the zone, 1 elsewhere ({report.local(NOW - 4000)}: Frigate 10 s; "
        f"track in no zone; no visit), missed {report.local(NOW - 3000)} "
        "(nearest track ended 490 s before); "
        f"3 track(s), 1 on the porch Frigate didn't have ({report.local(NOW - 3500)} 0.88, 10 s); "
        "detector on 1500 of 18000 frames: on cpu 3.0 fps, median 190 ms (1 h); "
        "on cuda 1.0 fps, median 180 ms (2 h)" in render_text(r)
    )


def test_porch_tracks_frigate_didnt_have_say_their_score_length_and_visit():
    # Two porch tracks with no Frigate arrival near them: one started a visit (its id is
    # the visit's event id), the other didn't. The report gives each one's best score and
    # length, and says which started a visit (#148).
    on = "own perception on (visits): go2rtc:8554/front_door_sub, zones porch"
    started = (
        NOW - 3001,
        "own_perception",
        f"own perception: person track {NOW - 3020:.6f}-own7 start={NOW - 3020:.1f} "
        f"end={NOW - 3008:.1f} zones=porch path=(0.40,0.90)->(0.41,0.90) best=0.57 hits=9",
    )
    log = own_log((NOW - 8000, "app", on), started, own_track(NOW - 2000, NOW - 1990, "porch"))
    greeted = visit(NOW - 3020, NOW - 2990, event_id=f"{NOW - 3020:.6f}-own7")
    r = build(
        inputs(
            arrivals=[],
            log_text=log,
            trigger_zones=("porch",),
            own_perception="visits",
            window_visits=[greeted],
            visits=[greeted],
        )
    )
    own = r["own_perception"]
    assert own["extra"] == [report.local(NOW - 3020), report.local(NOW - 2000)]
    assert own["extra_tracks"] == [
        {"at": report.local(NOW - 3020), "seconds": 12.0, "best": 0.57, "visit": "completed"},
        {"at": report.local(NOW - 2000), "seconds": 10.0, "best": 0.88, "visit": None},
    ]
    assert (
        f"2 on the porch Frigate didn't have (1 started a visit: {report.local(NOW - 3020)} "
        f"0.57, 12 s, visit: completed; {report.local(NOW - 2000)} 0.88, 10 s)"
    ) in render_text(r)


def test_a_miss_says_how_close_own_perceptions_nearest_track_was():
    # Someone greeted walks away: their track ends, and Frigate's porch event for them
    # starts 8 s later, past the 5 s slack. A miss, but the report shows the greeted visit
    # right before it, apart from a miss with no track anywhere near (#193).
    on = "own perception on (visits): go2rtc:8554/front_door_sub, zones porch"
    greeted_track = (
        NOW - 2970,
        "own_perception",
        f"own perception: person track {NOW - 3030:.6f}-own2 start={NOW - 3030:.1f} "
        f"end={NOW - 2975:.1f} zones=porch,door path=(0.40,0.90)->(0.70,0.95) best=0.81 hits=40",
    )
    log = own_log((NOW - 8000, "app", on), greeted_track, own_track(NOW - 900, NOW - 880, "-"))
    greeted = visit(NOW - 3030, NOW - 2975, event_id=f"{NOW - 3030:.6f}-own2")
    arrivals = [
        {"start_time": NOW - 3029, "end_time": NOW - 2990},  # seen: the greeted visit
        {"start_time": NOW - 2967, "end_time": NOW - 2955},  # them again, 8 s after
        {"start_time": NOW - 860, "end_time": NOW - 850},  # off the porch track: 10 s
    ]
    r = build(
        inputs(
            arrivals=arrivals,
            log_text=log,
            trigger_zones=("porch",),
            perception="own",
            own_perception="visits",
            window_visits=[greeted],
            visits=[greeted],
        )
    )
    own = r["own_perception"]
    assert own["missed"] == [report.local(NOW - 2967), report.local(NOW - 860)]
    assert own["missed_near"] == [
        {
            "at": report.local(NOW - 2967),
            "seconds": 12.0,
            "track": {"gap": 8.0, "when": "before", "in_zone": True, "visit": "completed"},
        },
        {
            "at": report.local(NOW - 860),
            "seconds": 10.0,
            "track": {"gap": 20.0, "when": "before", "in_zone": False, "visit": None},
        },
    ]
    # Still a miss: the check is unchanged, the line explains it.
    assert failing(r)["own_perception"] == (
        "own perception starts the visits but missed 2 of Frigate's porch arrivals: not greeted"
    )
    assert (
        f"missed {report.local(NOW - 2967)} (Frigate 12 s; nearest track ended 8 s before; "
        f"visit: completed), {report.local(NOW - 860)} (Frigate 10 s; nearest track outside "
        "the zone ended 20 s before)"
    ) in render_text(r)


def test_a_miss_with_no_track_at_all_says_so():
    own = {
        "missed": ["Sat 04:39"],
        "missed_near": [{"at": "Sat 04:39", "seconds": 3.5, "track": None}],
    }
    assert report.missed_near_text(own) == "Sat 04:39 (Frigate 3.5 s; no track of its own)"
    after = {"at": "Sat 05:00", "seconds": None, "track": None}
    after["track"] = {"gap": 6.0, "when": "after", "in_zone": True, "visit": "left"}
    own = {"missed": ["Sat 05:00"], "missed_near": [after]}
    expected = "Sat 05:00 (nearest track started 6 s after; visit: left)"
    assert report.missed_near_text(own) == expected


def test_misses_from_a_report_before_their_details_are_times_only():
    assert report.missed_near_text({"missed": ["Sat 04:39"]}) == "Sat 04:39"


def test_an_arrival_seen_elsewhere_says_where_its_track_was_and_what_visit_it_started():
    # Starting the visits, Frigate has someone on the porch while own perception's tracks
    # stay on the walkway: no visit, nobody greeted. A second one overlaps a track that did
    # start a visit (an earlier `left`), which makes it harmless (#197).
    on = "own perception on (visits): go2rtc:8554/front_door_sub, zones porch"
    left = (
        NOW - 2990,
        "own_perception",
        f"own perception: person track {NOW - 3010:.6f}-own2 start={NOW - 3010:.1f} "
        f"end={NOW - 2995:.1f} zones=door path=(0.80,0.95)->(0.40,0.50) best=0.80 hits=30",
    )
    log = own_log((NOW - 8000, "app", on), own_track(NOW - 2000, NOW - 1990, "walkway"), left)
    gone = visit(NOW - 3010, NOW - 2995, event_id=f"{NOW - 3010:.6f}-own2", outcome="left")
    arrivals = [
        {"start_time": NOW - 3000, "end_time": NOW - 2990},
        {"start_time": NOW - 2001, "end_time": NOW - 1995},
    ]
    r = build(
        inputs(
            arrivals=arrivals,
            log_text=log,
            trigger_zones=("porch",),
            perception="own",
            own_perception="visits",
            window_visits=[gone],
            visits=[gone],
        )
    )
    own = r["own_perception"]
    assert own["seen_elsewhere"] == [report.local(NOW - 3000), report.local(NOW - 2001)]
    assert own["elsewhere_near"] == [
        {"at": report.local(NOW - 3000), "seconds": 10.0, "zones": ["door"], "visits": ["left"]},
        {"at": report.local(NOW - 2001), "seconds": 6.0, "zones": ["walkway"], "visits": []},
    ]
    assert (
        f"2 elsewhere ({report.local(NOW - 3000)}: Frigate 10 s; track in door; visit: left, "
        f"{report.local(NOW - 2001)}: Frigate 6 s; track in walkway; no visit)"
    ) in render_text(r)


def test_elsewhere_from_a_report_before_its_details_is_a_number_only():
    assert report.elsewhere_text({"seen_elsewhere": ["Sat 04:39"]}) == "1 elsewhere"


def test_extra_tracks_from_a_report_before_their_details_are_times_only():
    own = {"extra": ["Sat 04:39", "Sat 11:43"]}
    assert report.extra_tracks_text(own) == "Sat 04:39, Sat 11:43"


def test_an_arrival_while_gatekeeper_restarted_isnt_an_own_perception_miss():
    arrivals = [
        {"id": "1-restart", "start_time": NOW - 4000, "end_time": NOW - 3990},
        {"id": "2-missed", "start_time": NOW - 2000, "end_time": NOW - 1990},
    ]
    on = "own perception on (shadow): go2rtc:8554/front_door_sub, zones porch"
    reading = "own perception reading rtsp://go2rtc:8554/front_door_sub"
    log = own_log(
        (NOW - 8000, "app", on),
        (NOW - 7990, "own_perception", reading),
        (NOW - 4010, "app", "Gatekeeper stopping (SIGTERM)"),
        (NOW - 3950, "app", "Gatekeeper 0.3.0 starting: camera=front_door"),
        (NOW - 3900, "app", "connected to MQTT rc=Success"),
        (NOW - 3850, "app", on),
        (NOW - 3845, "own_perception", reading),
    )
    r = build(
        inputs(
            arrivals=arrivals,
            log_text=log,
            trigger_zones=("porch",),
            own_perception="shadow",
            visits=[],
            window_visits=[],
        )
    )
    own = r["own_perception"]
    assert (own["arrivals"], own["seen"]) == (2, 0)
    assert own["missed"] == [report.local(NOW - 2000)]
    assert own["restarting"] == [report.local(NOW - 4000)]
    assert f"1 while Gatekeeper restarted ({report.local(NOW - 4000)})" in render_text(r)
    # And it wasn't greeted because Gatekeeper wasn't listening.
    assert [w["gatekeeper"] for w in r["arrivals"]["why"]] == [
        "not listening (Gatekeeper restarting)",
        None,
    ]


def test_own_perception_on_but_silent_fails_a_check():
    assert build(inputs())["own_perception"] is None
    assert "own_perception" not in failing(build(inputs()))
    assert failing(build(inputs(own_perception="shadow")))["own_perception"] == (
        "own perception is on but logged nothing"
    )


def button_log(*lines):
    return "### gatekeeper\n" + "".join(
        f"{stamp(ts)} {level:7s} gatekeeper.button [-] {message}\n" for ts, level, message in lines
    )


def test_the_doorbell_restarting_and_updating_is_reported():
    log = button_log(
        (
            NOW - 9000,
            "INFO",
            "listening for button presses on Reolink Video Doorbell WiFi "
            "(firmware v3.0.0.6460_2605211897)",
        ),
        (
            NOW - 6000,
            "ERROR",
            "doorbell button listener stopped: push events stopped (did the doorbell restart?)",
        ),
        (NOW - 5995, "ERROR", "doorbell button listener stopped: Cannot connect to host"),
        (
            NOW - 5850,
            "INFO",
            "listening for button presses on Reolink Video Doorbell WiFi "
            "(firmware v3.0.0.6700_2611010000)",
        ),
    )
    r = build(inputs(log_text=log))
    bell = r["doorbell"]
    assert bell["firmware"] == ["v3.0.0.6460_2605211897", "v3.0.0.6700_2611010000"]
    assert bell["listening"] and len(bell["stops"]) == 1
    assert bell["stops"][0]["back_minutes"] == 2.5
    assert "doorbell_button" not in failing(r)
    assert (
        "Doorbell: firmware v3.0.0.6460_2605211897 → v3.0.0.6700_2611010000 (updated); "
        f"button listener stopped: {report.local(NOW - 6000)}, back after 2.5 min" in render_text(r)
    )


def test_the_doorbell_button_not_listening_fails_a_check():
    log = button_log(
        (
            NOW - 9000,
            "INFO",
            "listening for button presses on Reolink Video Doorbell WiFi (firmware v3)",
        ),
        (NOW - 600, "ERROR", "doorbell button listener stopped: Cannot connect to host"),
    )
    r = build(inputs(log_text=log))
    assert failing(r)["doorbell_button"] == (
        f"the doorbell button isn't heard: its listener stopped at {report.local(NOW - 600)}"
    )
    assert build(inputs())["doorbell"] is None
    assert "doorbell_button" not in failing(build(inputs()))


def startup_log(*lines):
    """daily-report.sh's ``startup`` section: Gatekeeper's state lines from its whole log."""
    return "### startup\n" + "".join(
        f"{stamp(ts)} INFO    gatekeeper.{logger} [-] {message}\n" for ts, logger, message in lines
    )


BUTTON_ON = "listening for button presses on Reolink Video Doorbell WiFi (firmware v3)"
OWN_VISITS_ON = "own perception on (visits): go2rtc:8554/front_door_sub, zones porch"


def test_a_day_with_no_restart_keeps_the_state_gatekeeper_started_in():
    # Gatekeeper started two days ago and ran all day: its state lines are before the
    # window, in the container's whole log only.
    started = NOW - 2 * 86400
    startup = startup_log((started, "button", BUTTON_ON), (started, "app", OWN_VISITS_ON))
    log = own_log(own_track(NOW - 3000, NOW - 2990, "porch")) + startup
    r = build(inputs(log_text=log, trigger_zones=("porch",), perception="own"))

    assert r["doorbell"] == {"firmware": ["v3"], "listening": True, "stops": []}
    assert "doorbell_button" not in failing(r)
    assert r["own_perception"]["mode"] == "visits"
    text = render_text(r)
    assert "Doorbell: firmware v3" in text
    assert "Own perception (starts the visits, since " in text
    # The startup lines aren't the window's: no errors or warnings counted from them.
    assert "startup" not in r["logs"]["sources"]


def test_a_doorbell_listener_down_since_before_the_window_fails_its_check():
    stopped = NOW - 2 * 86400 + 60
    startup = startup_log(
        (NOW - 2 * 86400, "button", BUTTON_ON),
        (stopped, "button", "doorbell button listener stopped: Cannot connect to host"),
    )
    r = build(inputs(log_text=button_log() + startup))
    assert failing(r)["doorbell_button"] == (
        f"the doorbell button isn't heard: its listener stopped at {report.local(stopped)}"
    )


def test_a_doorbell_down_for_days_keeps_when_it_stopped_and_its_firmware():
    # Down since yesterday: button.py logs a stop on every failed reconnect, before the
    # window and through it. The outage began at the first stop, not the last retry
    # (Gatekeeper#240).
    stopped = NOW - 2 * 86400 + 60
    retries = [NOW - 86400 - 120, NOW - 86400 - 60]
    startup = startup_log(
        (NOW - 2 * 86400, "button", BUTTON_ON),
        *[
            (t, "button", "doorbell button listener stopped: Cannot connect to host")
            for t in [stopped, *retries, NOW - 600]
        ],
    )
    day = button_log(
        (NOW - 600, "WARNING", "doorbell button listener stopped: Cannot connect to host")
    )
    r = build(inputs(log_text=day + startup))
    assert r["doorbell"]["firmware"] == ["v3"]
    assert r["doorbell"]["stops"] == [
        {"at": report.local(stopped), "why": "Cannot connect to host", "back_minutes": None}
    ]
    assert failing(r)["doorbell_button"] == (
        f"the doorbell button isn't heard: its listener stopped at {report.local(stopped)}"
    )
    assert (
        f"Doorbell: firmware v3; button listener stopped: {report.local(stopped)}, not back"
        in render_text(r)
    )


def test_a_doorbell_line_with_no_firmware_known_leaves_it_out():
    log = button_log(
        (NOW - 600, "ERROR", "doorbell button listener stopped: Cannot connect to host")
    )
    text = render_text(build(inputs(log_text=log)))
    assert f"Doorbell: button listener stopped: {report.local(NOW - 600)}, not back" in text
    assert "firmware ;" not in text


def test_state_lines_inside_the_window_come_from_the_days_log_not_startup():
    # Restarted in the window: the whole log's lines are the day's own, read once.
    restart = NOW - 3000
    startup = startup_log(
        (NOW - 2 * 86400, "app", OWN_VISITS_ON.replace("(visits)", "(shadow)")),
        (restart, "app", OWN_VISITS_ON),
        (restart, "button", BUTTON_ON),
    )
    day = own_log((restart, "app", OWN_VISITS_ON), (restart, "button", BUTTON_ON))
    r = build(inputs(log_text=day + startup, trigger_zones=("porch",), perception="own"))
    assert r["doorbell"]["firmware"] == ["v3"] and not r["doorbell"]["stops"]
    # It was in shadow before the restart; the restart in the window switched it.
    assert r["own_perception"]["mode"] == "visits"


def test_own_perception_compares_from_its_first_track_before_a_restart():
    # Running all day; a deploy restarted it in the evening, so the window's only "on"
    # line is late. The morning's arrival still counts, and was seen.
    arrivals = [{"start_time": NOW - 9000, "end_time": NOW - 8990}]
    log = own_log(
        own_track(NOW - 8998, NOW - 8985, "porch"),
        (NOW - 3000, "app", "own perception on (shadow): go2rtc:8554/front_door_sub, zones porch"),
    )
    r = build(
        inputs(
            arrivals=arrivals, log_text=log, trigger_zones=("porch",), visits=[], window_visits=[]
        )
    )
    own = r["own_perception"]
    assert (own["arrivals"], own["seen"]) == (1, 1)
    assert own["since"] == report.local(NOW - 8998)


def test_the_doorbell_restarting_isnt_a_log_error():
    log = button_log(
        (
            NOW - 600,
            "ERROR",
            "Baichuan host 192.168.1.30: lost event subscription after 10.41 s and failed to "
            "reestablished connection",
        ),
    )
    assert "gatekeeper_log_errors" not in failing(build(inputs(log_text=log)))


def test_own_perception_since_is_within_the_window():
    # The first stats line, just after the window opens, covers the hour before it.
    log = own_log(
        (
            NOW - 24 * 3600 + 600,
            "own_perception",
            "own perception stats: 10800 frames in 3600 s, 0 through the detector "
            "(median 0 ms on cuda), 0 track(s) now",
        ),
    )
    own = build(inputs(log_text=log, trigger_zones=("porch",)))["own_perception"]
    assert own["since"] == report.local(NOW - 24 * 3600)
    assert own["devices"] == [{"device": "cuda", "hours": 1.0, "fps": 3.0, "detector_ms": None}]


def test_a_couriers_further_trips_are_counted_apart():
    first = visit(NOW - 3000, NOW - 2975, classification="no_response")
    trips = [visit(NOW - 2900, NOW - 2898, outcome="delivery_trip")]
    trips.append(visit(NOW - 2850, NOW - 2848, outcome="delivery_trip"))
    records = [first, *trips]
    r = build(
        inputs(
            visits=records,
            window_visits=records,
            arrivals=[{"start_time": t} for t in (NOW - 3000, NOW - 2900, NOW - 2850)],
            notifications=[
                {"ts": NOW - 2975, "event_id": first["event_id"], "ok": True, "seconds": 0.2}
            ],
        )
    )
    assert r["counts"]["visits"] == 1 and r["counts"]["delivery_trips"] == 2
    assert failing(r) == {}
    assert "2 more trip(s) of a delivery (not greeted, on purpose)" in render_text(r)
    left = visit(NOW - 9000, NOW - 8997, outcome="left")
    trip = visit(NOW - 8900, NOW - 8898, outcome="delivery_trip")
    assert report.return_gaps([left, trip]) == [{"seconds": 100, "greeted": False}]


def test_the_delivery_guess_is_held_to_the_owners_labels():
    from gatekeeper.report import delivery_guess_info

    guesses = {
        "a": {"guess": "delivery", "at": NOW - 100},
        "b": {"guess": "other", "at": NOW - 200},
        "c": {"guess": "delivery", "at": NOW - 300},
        "d": {"guess": "other", "at": NOW - 90000},  # before the window
    }
    labels = {"a": {"label": "ups"}, "b": {"label": "food"}, "c": {"label": "household"}}
    info = delivery_guess_info(guesses, labels, NOW - 86400)
    assert info == {
        "guessed": 3,
        "deliveries_guessed": 2,
        "deliveries": {"right": 1, "of": 2},
        "others": {"right": 0, "of": 1},
    }
    r = build(inputs(delivery_guess=info))
    assert (
        "Delivery guess (shadow): 3 visit(s) guessed, 2 as deliveries; against your labels so "
        "far, deliveries 1 of 2 right, others 0 of 1" in render_text(r)
    )
    assert delivery_guess_info({}, labels, 0) is None


def test_the_conversation_model_is_held_to_gatekeeper_and_the_labels():
    from gatekeeper.report import conversation_model_info, local

    def said(*turns):
        return [{"asked": "greeting_1", "heard": heard} for heard in turns]

    visits = [
        visit(NOW - 900, NOW - 880, "a", classification="likely_delivery", dialogue=said("UPS")),
        # The classified turn is the first the visitor spoke in.
        visit(
            NOW - 800,
            NOW - 770,
            "b",
            classification="cooperative_other",
            dialogue=said("", "is anyone home?"),
            details={"threat": {"level": 1}},
        ),
        visit(
            NOW - 700,
            NOW - 690,
            "c",
            classification="no_response",
            dialogue=said("open up", "now"),
            details={"threat": {"level": 3}},
        ),
        visit(NOW - 600, NOW - 590, "d", classification="solicitor", dialogue=said("solar")),
        visit(NOW - 500, NOW - 490, "e", classification="likely_delivery", dialogue=said("hi")),
        visit(NOW - 400, NOW - 390, "f", classification="likely_delivery"),  # not asked
    ]

    def turn(kind, action="reply", broken=(), seconds=1.0):
        return {"kind": kind, "action": action, "broken": list(broken), "seconds": seconds}

    answers = {
        "a": {"model": "m.gguf", "turns": [turn("delivery")], "camera": "Camera: one person."},
        "b": {
            "model": "m.gguf",
            "turns": [
                turn("nothing", "ask"),
                turn("guest", "warn", ["occupancy: nobody's home", "occupancy: 's home"], 2.5),
            ],
        },
        "c": {
            "model": "m.gguf",
            "turns": [turn("unclear", "ask_to_leave"), {"unusable": "x"}],
            "camera": None,  # it said nothing usable about the picture
        },
        "d": {"model": "m.gguf", "turns": [turn("service")]},
        "e": {"at": NOW, "error": "URLError: down"},
    }
    labels = {"a": {"label": "ups"}, "d": {"label": "solicitor"}, "b": {"label": "household"}}
    info = conversation_model_info(answers, visits, labels)
    assert info == {
        "visits": 5,
        "errors": 1,
        "turns": 6,
        "unusable": 1,
        "models": {"m.gguf": 4},
        "agrees": {"right": 2, "of": 4},  # a and b right; c (nothing) and d (solicitor) wrong
        "labels_agree": {"right": 1, "of": 2},
        "would_warn": {1: 1},
        "warned": [f"{local(NOW - 770)} (cooperative_other)"],
        "suspicious_not_warned": 1,
        "broken": {"occupancy": 1},
        "camera": {"described": 1, "not": 1},
        "waited": {"turns": 0, "max_seconds": 0.0},
        "median_seconds": 1.0,
        "max_seconds": 2.5,
    }
    r = build(inputs(conversation_model=info))
    line = (
        "Conversation model (shadow, m.gguf): 5 visit(s), 6 turn(s); its kind of visit agrees "
        "with Gatekeeper's 2 of 4, with your labels 1 of 2; would have warned 1 (threat level: "
        f"watch 1): {local(NOW - 770)} (cooperative_other); "
        "1 suspicious visit(s) it wouldn't have warned; 1 line(s) break a house rule "
        "(occupancy 1); 1 answer(s) unusable; described the picture of 1 (couldn't for 1); "
        "1 visit(s) not answered (its server was down); "
        "1.0 s median, 2.5 s max"
    )
    assert line in render_text(r)
    # As saved and read back: the levels are strings.
    assert line in render_text(json.loads(json.dumps(r)))
    # Reports from before Gatekeeper#195 have no ``warned``: the counts alone.
    del info["warned"]
    assert "watch 1); 1 suspicious" in render_text(build(inputs(conversation_model=info)))
    empty = conversation_model_info({}, visits, labels)
    assert "Conversation model (shadow): no visits answered" in render_text(
        build(inputs(conversation_model=empty))
    )
    assert "Conversation model" not in render_text(build(inputs()))


def test_waits_for_the_conversation_models_server_are_shown_apart():
    from gatekeeper.report import conversation_model_info

    visits = [
        visit(NOW - 900, NOW - 880, "a", classification="no_response"),
        visit(NOW - 800, NOW - 780, "b", classification="no_response"),
    ]
    answers = {
        "a": {"model": "m.gguf", "turns": [{"kind": "nothing", "action": "ask", "seconds": 1.2}]},
        # Asked while its server was loading: the answer's own time, and the wait apart.
        "b": {
            "model": "m.gguf",
            "turns": [{"kind": "nothing", "action": "ask", "seconds": 0.8, "waited": 150.4}],
        },
    }
    info = conversation_model_info(answers, visits, {})
    assert info["waited"] == {"turns": 1, "max_seconds": 150.4}
    assert info["max_seconds"] == 1.2
    text = render_text(build(inputs(conversation_model=info)))
    assert "1.2 s max; 1 turn(s) waited for its server (up to 150 s, not in the times)" in text
    # A day with no waits says nothing about them, and older reports have no ``waited``.
    del answers["b"]["turns"][0]["waited"]
    assert "waited" not in render_text(
        build(inputs(conversation_model=conversation_model_info(answers, visits, {})))
    )
    old = conversation_model_info(answers, visits, {})
    del old["waited"]
    assert "waited" not in render_text(build(inputs(conversation_model=old)))


def test_the_slowest_turns_waits_on_the_disk():
    from gatekeeper.report import conversation_model_info

    visits = [
        visit(NOW - 900, NOW - 880, "a", classification="no_response"),
        visit(NOW - 800, NOW - 780, "b", classification="no_response"),
    ]
    turn = {"kind": "nothing", "action": "ask"}
    slow = {**turn, "seconds": 72.9, "disk_waits": 41000, "swap_ins": 9000}
    fast = {**turn, "seconds": 1.1, "disk_waits": 2, "swap_ins": 0}
    answers = {
        "a": {"model": "m.gguf", "turns": [slow]},
        "b": {"model": "m.gguf", "turns": [fast]},
    }
    info = conversation_model_info(answers, visits, {})
    assert info["slowest_disk"] == {"disk_waits": 41000, "swap_ins": 9000}
    text = render_text(build(inputs(conversation_model=info)))
    assert "72.9 s max (the slowest waited on the disk 41000 times, 9000 pages from swap)" in text
    # Turns from before it was counted.
    for a in answers.values():
        for t in a["turns"]:
            del t["disk_waits"], t["swap_ins"]
    info = conversation_model_info(answers, visits, {})
    assert "slowest_disk" not in info
    assert "on the disk" not in render_text(build(inputs(conversation_model=info)))


def test_knocks_are_counted():
    knocks = [
        {"at": NOW - 3600, "score": 0.9, "on_camera": False, "in_visit": False},
        {"at": NOW - 1800, "score": 0.7, "on_camera": True, "in_visit": True},
    ]
    r = build(inputs(knocks=knocks))
    assert r["knocks"]["heard"] == 2 and r["knocks"]["nobody_on_camera"] == 1
    assert (
        f"Knocks heard (shadow): 2 (1 with nobody on camera, 1 during a visit): "
        f"{report.local(NOW - 3600)} 0.90 (nobody on camera), "
        f"{report.local(NOW - 1800)} 0.70 (during a visit)" in render_text(r)
    )
    assert r["knocks"]["list"][0] == {
        "at": report.local(NOW - 3600),
        "score": 0.9,
        "on_camera": False,
        "in_visit": False,
    }
    assert r["knocks"]["at"] == [report.local(NOW - 3600), report.local(NOW - 1800)]
    assert "Knocks heard (shadow): 0; no checks logged" in render_text(build(inputs(knocks=[])))
    assert "Knocks heard" not in render_text(build(inputs()))  # the listener is off


def test_a_knock_with_no_score_or_place_is_just_its_time():
    knocks = [{"at": NOW - 600, "on_camera": True}]
    r = build(inputs(knocks=knocks))
    assert f"0 during a visit): {report.local(NOW - 600)}; " in render_text(r)


def test_a_knock_listener_that_starts_visits_says_so():
    knocked = visit(NOW - 1800, NOW - 1770, trigger="knock", classification="no_response")
    knocks = [{"at": NOW - 1801, "score": 0.6, "on_camera": True, "in_visit": False}]
    r = build(
        inputs(
            visits=[knocked],
            window_visits=[knocked],
            notifications=[
                {"ts": NOW - 1770, "event_id": knocked["event_id"], "ok": True, "seconds": 0.8}
            ],
            knocks=knocks,
            knock_listener="on",
        )
    )
    assert r["knocks"]["listener"] == "on"
    text = render_text(r)
    assert "Knocks heard (a knock starts a visit): 1 (0 with nobody on camera" in text
    assert "(shadow)" not in text
    assert "Visits: 1 (person 0, button 0, knock 1)" in text
    # Shadow, as before; and no "knock" in the breakdown without a knock-started visit.
    text = render_text(build(inputs(knocks=knocks)))
    assert "Knocks heard (shadow): 1" in text and "knock 0" not in text
    assert "Visits: 1 (person 1, button 0):" in text


def knock_stats_line(ts: float, checks: int, top: str, seconds: int = 3600) -> str:
    return (
        f"{stamp(ts)} INFO     gatekeeper.knock [-] knock listener stats: "
        f"{checks} check(s) in {seconds} s, top score {top}\n"
    )


def test_the_knock_listeners_checks_show_it_listening():
    log = "### gatekeeper\n" + "".join(
        knock_stats_line(NOW - ago, n, top)
        for ago, n, top in ((7200, 12, "0.04"), (3600, 0, "0.00"), (60, 25, "0.31"))
    )
    r = build(inputs(knocks=[], log_text=log))
    top_at = report.local(report.log_time(stamp(NOW - 60)[:19]))
    assert r["knocks"] == {
        "heard": 0,
        "nobody_on_camera": 0,
        "during_visit": 0,
        "at": [],
        "list": [],
        "listener": "shadow",
        "stats_hours": 3,
        "checks": 37,
        "top_score": 0.31,
        "top_at": top_at,
        "checked_to": top_at,
        "top_before_window": False,
    }
    expected = f"Knocks heard (shadow): 0; 37 sound(s) checked to {top_at}, top score 0.31"
    expected += f" in the hour to {top_at}"
    assert expected + "\n" in render_text(r) + "\n"


def test_a_top_score_from_the_hour_that_began_before_the_window_says_so():
    # The listener's hours run from Gatekeeper's start: the window's first stats line
    # also covers the 35 minutes before it, when the previous report's last knock was.
    window_start = NOW - 24 * 3600
    log = "### gatekeeper\n" + "".join(
        knock_stats_line(ts, n, top)
        for ts, n, top in ((window_start + 25 * 60, 140, "0.66"), (NOW - 600, 90, "0.31"))
    )
    r = build(inputs(knocks=[], knock_listener="on", log_text=log))
    assert r["knocks"]["top_score"] == 0.66 and r["knocks"]["top_before_window"] is True
    assert "top score 0.66 in the hour to " in render_text(r)
    assert ", which began before this report's window" in render_text(r)
    # An hour wholly inside the window says nothing more.
    log = "### gatekeeper\n" + knock_stats_line(window_start + 3700, 140, "0.66")
    r = build(inputs(knocks=[], knock_listener="on", log_text=log))
    assert r["knocks"]["top_before_window"] is False
    assert "began before" not in render_text(r)


def test_the_knock_line_says_when_its_checks_stop():
    # The window's last stats line is 40 minutes before the report: a knock heard after it
    # isn't in the count or the top score, and the line says where the checks stop (#218).
    log = "### gatekeeper\n" + "".join(
        knock_stats_line(NOW - ago, n, top)
        for ago, n, top in ((6000, 90, "0.26"), (2400, 80, "0.12"))
    )
    knocks = [{"at": NOW - 900, "score": 0.91, "on_camera": False, "in_visit": False}]
    r = build(inputs(knocks=knocks, knock_listener="on", log_text=log))
    to = report.local(report.log_time(stamp(NOW - 2400)[:19]))
    assert r["knocks"]["checked_to"] == to and r["knocks"]["top_score"] == 0.26
    text = render_text(r)
    assert f"0.91 (nobody on camera); 170 sound(s) checked to {to}, top score 0.26" in text
    # No stats line: nothing to say.
    r = build(inputs(knocks=knocks, knock_listener="on"))
    assert r["knocks"]["checked_to"] is None and "no checks logged" in render_text(r)


def test_a_quiet_knock_listener_has_no_top_score_time():
    log = (
        "### gatekeeper\n2026-10-28 10:00:00,000 INFO     gatekeeper.knock [-] knock listener "
        "stats: 0 check(s) in 3600 s, top score 0.00\n"
    )
    r = build(inputs(knocks=[], log_text=log))
    assert r["knocks"]["top_score"] == 0.0 and r["knocks"]["top_at"] is None
    to = r["knocks"]["checked_to"]
    assert f"0 sound(s) checked to {to}, top score 0.00\n" in render_text(r) + "\n"
    assert "in the hour to" not in render_text(r)


def test_the_owners_labels_are_compared_with_what_gatekeeper_did():
    labelled = [
        visit(NOW - 9000, NOW - 8997, outcome="left", label="food"),
        visit(NOW - 5000, NOW - 4970, classification="no_response", label="groceries"),
        visit(NOW - 4900, NOW - 4898, outcome="delivery_trip", label="groceries"),
        {"event_id": "1700000000.0-gone", "label": "ups"},  # older than the log
    ]
    r = build(inputs(labelled=labelled))
    assert r["counts"]["labels"] == {
        "food": {"left": 1},
        "groceries": {"no_response": 1, "delivery_trip": 1},
        "ups": {"?": 1},
    }
    assert (
        "Your labels (Visits page): Food delivery (pizza, DoorDash, Uber Eats...) 1 "
        "(Gatekeeper: left 1); Groceries (Instacart, Walmart...) 2 (Gatekeeper: "
        "no_response 1, delivery_trip 1); UPS 1 (Gatekeeper: ? 1)" in render_text(r)
    )


def test_a_label_that_disagrees_with_a_face_recognition_names_the_visit():
    courier = visit(NOW - 9000, NOW - 8990, outcome="household", label="amazon")
    courier["details"] = {"name": "Alex", "greeted": True}
    home = visit(NOW - 5000, NOW - 4990, outcome="household", label="household")
    home["details"] = {"name": "Sam", "greeted": False}
    r = build(inputs(labelled=[courier, home, visit(NOW - 4000, NOW - 3990, label="ups")]))
    assert r["counts"]["labels_face_disputed"] == [
        {"at": report.local(NOW - 9000), "name": "Alex", "label": "amazon"}
    ]
    assert (
        "Labelled otherwise after a face recognition (a false face match? check the "
        f"snapshot): {report.local(NOW - 9000)} Alex → Amazon delivery" in render_text(r)
    )


def test_labels_that_agree_with_a_face_recognition_add_no_line():
    home = visit(NOW - 5000, NOW - 4990, outcome="household", label="household")
    r = build(inputs(labelled=[home]))
    assert r["counts"]["labels_face_disputed"] == []
    assert "face recognition" not in render_text(r)


def test_which_no_answer_lines_get_people_talking():
    def silent(start, key, heard=""):
        return visit(
            start,
            start + 20,
            classification="no_response" if not heard else "cooperative_other",
            dialogue=[{"asked": "greeting", "heard": ""}, {"asked": key, "heard": heard}],
        )

    visits = [
        silent(NOW - 9000, "no_answer_3"),
        silent(NOW - 8000, "no_answer_3", heard="Oh sorry, I'm here for the meter"),
        silent(NOW - 7000, "no_answer_5"),
    ]
    texts = {"no_answer_3": "Press one to explain why you're here. Press two to leave."}
    r = build(inputs(visits=visits, window_visits=visits, line_texts=texts, notifications=[]))
    assert r["counts"]["no_answer_lines"] == {
        "no_answer_3": {"said": 2, "answered": 1},
        "no_answer_5": {"said": 1, "answered": 0},
    }
    assert r["counts"]["greeting_lines"] == {"greeting": {"said": 3, "answered": 0}}
    text = render_text(r)
    assert "Greetings: said 3 time(s), answered 0" in text
    assert (
        "No-answer lines: said 3 time(s), answered 1; answered after no_answer_3 1/2 (Press "
        "one to explain why you're here. Pr...)" in text
    )


def test_send_offs_are_counted():
    gone = visit(
        NOW - 4000, NOW - 3990, classification="no_response", details={"walked_away": True}
    )
    r = build(inputs(visits=[gone], window_visits=[gone], notifications=[]))
    assert r["counts"]["walked_away"] == 1
    assert "Walked away after the greeting: 1 (a send-off, not the no-answer line)" in render_text(
        r
    )


def test_gatekeepers_own_clips_are_reported():
    log = own_log(
        (NOW - 9000, "app", "recording clips to /clips"),
        (NOW - 5000, "recording", "recording 1800000000.100.mp4"),
        (NOW - 4980, "recording", "recorded 1800000000.100.mp4: 20 s, 1 person(s), 10.5 MB"),
        (NOW - 3000, "recording", "recorded 1800002000.100.mp4: 70 s, 2 person(s), 36.0 MB"),
        (NOW - 1000, "recording", "recording failed"),
    )
    r = build(inputs(log_text=log))
    assert r["recording"] == {"clips": 2, "minutes": 1.5, "people": 3, "mb": 46, "failed": 1}
    assert failing(r)["recording"] == "1 recording(s) failed"
    assert "Recording: 2 clip(s), 1.5 min, 46 MB, 3 person(s) pictured; 1 failed" in render_text(r)
    assert build(inputs())["recording"] is None


HUB = "abcdefghij.gatekeeperhome.net"


def day(days_from_now):
    return datetime.datetime.fromtimestamp(NOW + days_from_now * 86400, datetime.UTC).date()


def test_the_hub_name_and_its_certificate_are_reported():
    log = own_log(
        (NOW - 9000, "hubname", f"hub name: new certificate for {HUB} until {day(90)}"),
        (
            NOW - 9000,
            "hubname",
            f"hub name: {HUB} points at 192.168.1.20; certificate until {day(90)}",
        ),
    )
    r = build(inputs(log_text=log))
    hub = r["hub_name"]
    assert (hub["name"], hub["address"], hub["new_certificates"]) == (HUB, "192.168.1.20", 1)
    assert hub["days_left"] == 89  # it runs out at the start of that day, in UTC
    assert "hub_name" not in failing(r)
    assert (
        f"Hub name: {HUB} → 192.168.1.20, certificate until {day(90)} (89 days); "
        "1 new certificate(s)"
    ) in render_text(r)
    assert build(inputs())["hub_name"] is None


def test_a_hub_name_certificate_not_renewed_fails_its_check():
    log = own_log(
        (
            NOW - 9000,
            "hubname",
            "hub name: couldn't get the name or its certificate: Let's Encrypt refused "
            "(rateLimited); trying again in 24 h",
        ),
        (
            NOW - 8000,
            "hubname",
            f"hub name: {HUB} points at 192.168.1.20; certificate until {day(11)} "
            "(Let's Encrypt staging)",
        ),
    )
    r = build(inputs(log_text=log))
    assert r["hub_name"]["staging"] and r["hub_name"]["failures"] == 1
    assert failing(r)["hub_name"] == "the hub name's certificate runs out in 10 day(s)"
    assert "(10 days, Let's Encrypt staging); 1 failed try(ies)" in render_text(r)


def test_a_hub_name_that_gave_up_or_has_no_certificate_fails_its_check():
    gave_up = own_log(
        (
            NOW - 9000,
            "hubname",
            "hub name: the name service refused: unknown or used claim code; giving up until "
            "Gatekeeper restarts",
        ),
    )
    r = build(inputs(log_text=gave_up))
    assert failing(r)["hub_name"] == "the hub name gave up (its claim code or name refused)"
    assert "Hub name: no certificate yet; gave up" in render_text(r)
    dropped = own_log(
        (
            NOW - 9000,
            "hubname",
            f"hub name: {HUB} doesn't resolve to 192.168.1.20 on this network (no address); "
            "a router that blocks DNS rebinding needs it allowed (README, Hub name)",
        ),
    )
    r = build(inputs(log_text=dropped))
    assert r["hub_name"]["dns_drops_it"]
    assert failing(r)["hub_name"] == "the hub name has no certificate"
    assert "the home network's DNS drops the name" in render_text(r)


def test_with_own_perception_starting_the_visits_its_tracks_are_the_arrivals():
    visit_start = NOW - 5000
    greeted = visit(visit_start, visit_start + 30)
    log = own_log(
        (NOW - 9000, "app", "own perception on (visits): go2rtc:8554/front_door_sub, zones porch"),
        own_track(visit_start - 3, visit_start + 20, "porch,door"),  # greeted
        own_track(NOW - 3000, NOW - 2990, "porch"),  # not greeted
        own_track(NOW - 2000, NOW - 1990, "-"),  # on the walkway: not an arrival
    )
    r = build(
        inputs(
            arrivals=None,  # no Frigate (a hub): not a problem now
            log_text=log,
            trigger_zones=("porch",),
            perception="own",
            visits=[greeted],
            window_visits=[greeted],
        )
    )
    assert r["arrivals"]["total"] == 2 and r["arrivals"]["by"] == "own perception"
    assert [m["start"] for m in r["arrivals"]["why"]] == [report.local(NOW - 3000)]
    assert failing(r)["arrivals_greeted"] == "1 porch arrival(s) not greeted"
    assert "frigate_api" not in failing(r)
    text = render_text(r)
    assert "Porch arrivals (own perception): 2, not greeted 1" in text
    assert f"Own perception (starts the visits, since {report.local(NOW - 9000)})" in text


def test_own_perception_starting_the_visits_fails_a_check_for_frigates_arrivals_it_missed():
    # It stopped seeing anyone: its own tracks (the arrivals) are all greeted, but Frigate
    # saw people on the porch it missed, and nobody greeted them.
    on = "own perception on (visits): go2rtc:8554/front_door_sub, zones porch"
    log = own_log(
        (NOW - 9000, "app", "own perception on (shadow): go2rtc:8554/front_door_sub, zones porch"),
        (NOW - 6000, "app", on),
        own_track(NOW - 5000, NOW - 4990, "porch"),
    )
    greeted = visit(NOW - 4998, NOW - 4970)
    arrivals = [
        {"start_time": NOW - 8000, "end_time": NOW - 7990},  # missed in shadow: data only
        {"start_time": NOW - 4999, "end_time": NOW - 4990},  # seen, greeted
        {"start_time": NOW - 3000, "end_time": NOW - 2990},  # missed
        {"start_time": NOW - 2000, "end_time": NOW - 1990},  # missed
    ]
    r = build(
        inputs(
            arrivals=arrivals,
            log_text=log,
            trigger_zones=("porch",),
            perception="own",
            own_perception="shadow",
            visits=[greeted],
            window_visits=[greeted],
        )
    )
    assert "arrivals_greeted" not in failing(r)
    assert r["own_perception"]["missed_visits"] == 2
    assert failing(r)["own_perception"] == (
        "own perception starts the visits but missed 2 of Frigate's porch arrivals: not greeted"
    )
    assert [c["name"] for c in r["checks"]].count("own_perception") == 1
    # In shadow mode its misses are data, not a failed check.
    shadow = build(
        inputs(
            arrivals=arrivals,
            log_text=log.replace(on, "own perception on (shadow): go2rtc:8554/front_door_sub"),
            trigger_zones=("porch",),
            own_perception="shadow",
            visits=[greeted],
            window_visits=[greeted],
        )
    )
    assert shadow["own_perception"]["missed_visits"] is None
    assert "own_perception" not in failing(shadow)


def own_stats(end, frames, seconds=3600):
    return (
        end,
        "own_perception",
        f"own perception stats: {frames} frames in {seconds} s, 0 through the detector "
        "(median 0 ms on cuda), 0 track(s) now",
    )


def test_hours_with_the_camera_down_fail_a_check_when_own_perception_starts_the_visits():
    # The camera went dark for two hours: the stats lines kept coming, with almost no
    # frames, and with nothing seen there was nothing to miss.
    log = own_log(
        (NOW - 5 * 3600, "app", "own perception on (visits): go2rtc:8554/front_door_sub"),
        own_stats(NOW - 4 * 3600, 18000),  # 5 fps
        own_stats(NOW - 3 * 3600, 40),  # the stream down
        own_stats(NOW - 2 * 3600, 0),
        own_stats(NOW - 3600, 9000),  # back half-way through: 2.5 fps, not blind
        own_stats(NOW - 3000, 0, seconds=300),  # a restart's short line isn't judged
    )
    r = build(
        inputs(arrivals=[], log_text=log, trigger_zones=("porch",), perception="own", visits=[])
    )
    blind = [report.local(NOW - 3 * 3600), report.local(NOW - 2 * 3600)]
    assert r["own_perception"]["blind"] == blind
    assert "arrivals_greeted" not in failing(r) and "own_perception" not in failing(r)
    assert failing(r)["camera_watched"] == (
        f"the camera was blind for 2 hour(s) (to {', '.join(blind)}): "
        "nobody at the door could be seen"
    )
    assert "; blind 2 h (under 1 fps)" in render_text(r)
    # With Frigate starting the visits, they're shown but don't fail.
    shadow = build(
        inputs(
            arrivals=[],
            log_text=log.replace("(visits)", "(shadow)"),
            trigger_zones=("porch",),
            own_perception="shadow",
            visits=[],
        )
    )
    assert shadow["own_perception"]["blind"] == blind
    assert "camera_watched" not in failing(shadow)
    # A healthy day: the check passes.
    healthy = build(
        inputs(
            arrivals=[],
            log_text=own_log(
                (NOW - 5 * 3600, "app", "own perception on (visits): go2rtc:8554/front_door_sub"),
                own_stats(NOW - 3600, 18000),
            ),
            trigger_zones=("porch",),
            perception="own",
            visits=[],
        )
    )
    assert [c["ok"] for c in healthy["checks"] if c["name"] == "camera_watched"] == [True]


def stream_ended(ts):
    return (ts, "own_perception", "own perception: stream ended; reconnecting in 30 s")


def test_an_outage_shorter_than_a_stats_hour_fails_camera_watched():
    # The stream was down for ~36 min inside one stats hour, which still averaged over
    # 1 fps: only own perception's reconnect lines, ~30 s apart, show how long.
    start = NOW - 2 * 3600
    down = [stream_ended(start + 32 * i) for i in range(68)]  # 35.7 min
    blip = [stream_ended(NOW - 1800)]  # one dropout, reconnected at once
    reboot = [stream_ended(NOW - 1200 + 30 * i) for i in range(10)]  # 4.5 min
    on = (NOW - 5 * 3600, "app", "own perception on (visits): go2rtc:8554/front_door_sub")
    hour = own_stats(start + 3600, 7000)  # ~1.9 fps over the hour: not blind
    log = own_log(on, *down, hour, *blip, *reboot, own_stats(NOW - 60, 18000))
    r = build(
        inputs(arrivals=[], log_text=log, trigger_zones=("porch",), perception="own", visits=[])
    )
    own = r["own_perception"]
    assert own["blind"] == []
    assert own["outages"] == [
        {"from": report.local(start), "to": report.local(start + 32 * 67), "minutes": 36}
    ]
    text = f"36 min ({report.local(start)} to {report.local(start + 32 * 67).split()[-1]})"
    assert failing(r)["camera_watched"] == (
        f"the camera's stream was down for {text}: nobody at the door could be seen"
    )
    assert f"; stream down {text}" in render_text(r)
    # In shadow mode (Frigate starts the visits) it's shown, not failed.
    shadow = build(
        inputs(
            arrivals=[],
            log_text=log.replace("(visits)", "(shadow)"),
            trigger_zones=("porch",),
            own_perception="shadow",
            visits=[],
        )
    )
    assert shadow["own_perception"]["outages"] == own["outages"]
    assert "camera_watched" not in failing(shadow)
    # Without the long stretch, a blip and a short reboot stay green.
    short = build(
        inputs(
            arrivals=[],
            log_text=own_log(on, hour, *blip, *reboot, own_stats(NOW - 60, 18000)),
            trigger_zones=("porch",),
            perception="own",
            visits=[],
        )
    )
    assert short["own_perception"]["outages"] == []
    assert "camera_watched" not in failing(short)


def test_an_outage_across_midnight_names_both_days():
    same_day = [{"from": "Mon 09:00", "to": "Mon 09:36", "minutes": 36}]
    assert report.outages_text(same_day) == "36 min (Mon 09:00 to 09:36)"
    other_day = [{"from": "Fri 23:50", "to": "Sat 00:10", "minutes": 20}]
    assert report.outages_text(other_day) == "20 min (Fri 23:50 to Sat 00:10)"


def test_own_perceptions_arrivals_count_from_the_switch():
    # Frigate started the visits until a restart in the evening; own perception's tracks
    # before then were shadow tracks, not arrivals it had to greet.
    log = own_log(
        (NOW - 9000, "app", "own perception on (shadow): go2rtc:8554/front_door_sub, zones porch"),
        own_track(NOW - 8000, NOW - 7990, "porch"),  # Frigate's time (and it had nobody)
        (NOW - 4000, "app", "own perception on (visits): go2rtc:8554/front_door_sub, zones porch"),
        own_track(NOW - 3000, NOW - 2990, "porch"),
    )
    r = build(
        inputs(arrivals=[], log_text=log, trigger_zones=("porch",), perception="own", visits=[])
    )
    assert r["arrivals"]["total"] == 1 and r["arrivals"]["since"] == report.local(NOW - 4000)
    assert f"Porch arrivals (own perception) since {report.local(NOW - 4000)}: 1" in render_text(r)


def test_threat_signs_are_counted():
    at = time.mktime((2026, 3, 3, 14, 5, 0, 0, 0, -1))
    visits = [
        {"ts": at, "event_id": "a"},
        {
            "ts": at,
            "event_id": "b",
            "details": {
                "threat": {
                    "level": 2,
                    "signs": ["asks_occupancy", "asks_entry"],
                    "reasons": [],
                    "acted": True,
                }
            },
        },
        {
            "ts": at,
            "event_id": "c",
            "details": {
                "threat": {"level": 1, "signs": ["asks_occupancy"], "reasons": [], "acted": False}
            },
        },
    ]
    assert report.threat_info(visits) == {
        "visits": 2,
        "levels": {2: 1, 1: 1},
        "signs": {"asks_occupancy": 2, "asks_entry": 1},
        "acted": 1,
        "at": ["Tue 14:05", "Tue 14:05"],
    }


def test_the_relay_tunnel_route_and_live_are_reported():
    log = own_log(
        (NOW - 9000, "tunnel", "relay: tunnel up through relay.gatekeeperhome.net"),
        (NOW - 8999, "tunnel", "relay: the hub's name points at the relay"),
        (NOW - 8000, "tunnel", "relay: Live away from home goes through the relay"),
        (NOW - 7000, "tunnel", "relay: the tunnel closed; connecting again"),
        (NOW - 6999, "tunnel", "relay: the hub's name points home"),
        (NOW - 6990, "tunnel", "relay: couldn't connect (timed out); trying again"),
        (NOW - 6900, "tunnel", "relay: tunnel up through relay.gatekeeperhome.net"),
        (NOW - 6899, "tunnel", "relay: the hub's name points at the relay"),
        (NOW - 5000, "tunnel", "relay: no TURN credentials for Live away from home (403)"),
    )
    r = build(inputs(log_text=log))
    assert r["relay"] == {
        "state": "up",
        "relay": "relay.gatekeeperhome.net",
        "why": None,
        "ups": 2,
        "closed": 1,
        "connect_failures": 1,
        "route": "relay",
        "route_failures": 0,
        "live": "through the relay",
        "turn_failures": 1,
    }
    assert (
        "Relay: tunnel up through relay.gatekeeperhome.net; up 2 time(s); closed 1 time(s); "
        "couldn't connect 1 time(s); the hub's name points at the relay; Live away from home "
        "goes through the relay; TURN refused 1 time(s)"
    ) in render_text(r)
    assert build(inputs())["relay"] is None


def test_the_relay_says_why_it_is_off():
    short = own_log(
        (
            NOW - 9000,
            "app",
            "relay: off: the web page's password is shorter than 12 characters, and through "
            "the relay the page faces the internet (README, Away from home)",
        ),
    )
    r = build(inputs(log_text=short))
    assert r["relay"]["state"] == "off"
    assert (
        "Relay: off (the web page's password is shorter than 12 characters, and through the "
        "relay the page faces the internet)"
    ) in render_text(r)
    no_plus = own_log(
        (
            NOW - 9000,
            "tunnel",
            "relay: off (the name service refused: no Cloud Plus); asking again in an hour",
        ),
        (NOW - 8999, "tunnel", "relay: the hub's name points home"),
    )
    r = build(inputs(log_text=no_plus))
    assert r["relay"]["why"] == "the name service refused: no Cloud Plus"
    assert (
        "Relay: off (the name service refused: no Cloud Plus); the hub's name points home"
        in render_text(r)
    )


def test_a_day_with_no_restart_keeps_the_relay_state_it_began_in():
    # Up for two days, nothing changed in the window: tunnel.py's state and route lines
    # are in the container's whole log only (Gatekeeper#236).
    started = NOW - 2 * 86400
    startup = startup_log(
        (started, "tunnel", "relay: tunnel up through relay.gatekeeperhome.net"),
        (started + 1, "tunnel", "relay: the hub's name points at the relay"),
    )
    day = own_log((NOW - 5000, "tunnel", "relay: Live away from home goes through the relay"))
    r = build(inputs(log_text=day + startup))
    assert r["relay"] == {
        "state": "up",
        "relay": "relay.gatekeeperhome.net",
        "why": None,
        "ups": 0,  # the day began up; it didn't come up in the window
        "closed": 0,
        "connect_failures": 0,
        "route": "relay",
        "route_failures": 0,
        "live": "through the relay",
        "turn_failures": 0,
    }
    assert (
        "Relay: tunnel up through relay.gatekeeperhome.net; the hub's name points at the relay; "
        "Live away from home goes through the relay"
    ) in render_text(r)
    # Nothing at all in the window: the line still says how the day began.
    assert build(inputs(log_text=startup))["relay"]["state"] == "up"


def test_a_tunnel_down_since_before_the_window_reads_down_not_unknown():
    startup = startup_log(
        (NOW - 2 * 86400, "tunnel", "relay: tunnel up through relay.gatekeeperhome.net"),
        (NOW - 2 * 86400 + 1, "tunnel", "relay: the hub's name points at the relay"),
        (NOW - 86400 - 600, "tunnel", "relay: the tunnel closed; connecting again"),
        (NOW - 86400 - 599, "tunnel", "relay: the hub's name points home"),
    )
    r = build(inputs(log_text=startup))
    relay = r["relay"]
    assert (relay["state"], relay["route"], relay["closed"]) == ("failing", "home", 0)
    assert "Relay: tunnel down, connecting again; the hub's name points home" in render_text(r)


def test_relay_lines_inside_the_window_win_over_the_state_before_it():
    startup = startup_log(
        (NOW - 2 * 86400, "tunnel", "relay: tunnel up through relay.gatekeeperhome.net"),
        (NOW - 7000, "tunnel", "relay: the tunnel closed; connecting again"),
        (NOW - 6900, "tunnel", "relay: tunnel up through relay2.gatekeeperhome.net"),
    )
    day = own_log(
        (NOW - 7000, "tunnel", "relay: the tunnel closed; connecting again"),
        (NOW - 6900, "tunnel", "relay: tunnel up through relay2.gatekeeperhome.net"),
    )
    r = build(inputs(log_text=day + startup))
    assert (r["relay"]["state"], r["relay"]["relay"]) == ("up", "relay2.gatekeeperhome.net")
    assert (r["relay"]["ups"], r["relay"]["closed"]) == (1, 1)  # counted once, from the day
    assert "startup" not in r["logs"]["sources"]


def test_wrong_passwords_are_counted_by_address():
    log = own_log(
        (NOW - 9000, "logins", "web: a wrong password from 192.168.1.31 (1 in 15 min)"),
        (NOW - 8990, "logins", "web: a wrong password from 192.168.1.31 (2 in 15 min)"),
        (NOW - 5000, "logins", "web: a wrong password from 172.18.0.1 (1 in 15 min)"),
    )
    r = build(inputs(log_text=log))
    assert r["wrong_passwords"] == {
        "count": 3,
        "addresses": {"192.168.1.31": 2, "172.18.0.1": 1},
    }
    assert (
        "Wrong passwords on the web page: 3 (from 172.18.0.1 ×1, 192.168.1.31 ×2)" in render_text(r)
    )
    assert build(inputs())["wrong_passwords"] is None


def test_live_page_starts_and_failures_are_counted():
    log = own_log(
        (NOW - 9000, "live", "live view started (low resolution; go2rtc answered in 0.3 s)"),
        (NOW - 8000, "live", "live view started (HD; go2rtc answered in 1.8 s)"),
        (NOW - 7000, "live", "live view started (low resolution; go2rtc answered in 0.4 s)"),
        (NOW - 6000, "live", "live view: go2rtc didn't answer for front_door_live: timed out"),
    )
    r = build(inputs(log_text=log))
    assert r["web_app"]["live"] == {
        "started": 3,
        "hd": 1,
        "answer_median": 0.4,
        "answer_max": 1.8,
        "failed": 1,
    }
    assert (
        "Live: started 3 time(s) (HD 1), go2rtc answered in 0.4 s median, 1.8 s max; "
        "1 failed (go2rtc didn't answer)" in render_text(r)
    )
    # Nobody opened Live: nothing said.
    assert "live" not in build(inputs())["web_app"]
    assert "Live:" not in render_text(build(inputs()))


def test_live_page_that_only_failed_is_shown():
    log = own_log(
        (NOW - 6000, "live", "live view: go2rtc didn't answer for front_door_live_hd: refused"),
    )
    r = build(inputs(log_text=log))
    assert r["web_app"]["live"]["started"] == 0
    assert "Live: started 0 time(s); 1 failed (go2rtc didn't answer)" in render_text(r)


def test_live_line_reads_what_live_py_logs(caplog, monkeypatch):
    import logging

    from gatekeeper import live
    from gatekeeper.report import LIVE_FAILED, LIVE_STARTED

    view = live.LivePage("http://go2rtc:1984", "front_door_live", "front_door_live_hd")
    monkeypatch.setattr(view, "_answer", lambda src, sdp: "v=0 answer")
    with caplog.at_level(logging.INFO, logger=live.log.name):
        view.offer("v=0 offer")
        view.offer("v=0 offer", hd=True)
    started = [LIVE_STARTED.match(r.getMessage()) for r in caplog.records]
    assert [m["quality"] for m in started if m] == ["low resolution", "HD"]

    def refuse(*args, **kwargs):
        raise OSError("refused")

    monkeypatch.undo()  # the real _answer, with go2rtc refusing
    monkeypatch.setattr(live.urllib.request, "urlopen", refuse)
    caplog.clear()
    with caplog.at_level(logging.INFO, logger=live.log.name), pytest.raises(ValueError):
        view.offer("v=0 offer")
    assert any(LIVE_FAILED.match(r.getMessage()) for r in caplog.records)
