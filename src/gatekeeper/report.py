"""Daily report on a running Gatekeeper: what happened at the door in the last 24 hours,
checked against what Gatekeeper should do.

It runs inside the gatekeeper container (``python -m gatekeeper.report``), so the report
always comes from the code that's deployed. ``scripts/rig/daily-report.sh`` passes in what
only the host can see (restarts, recording audio and what ``audio-check.sh`` did,
deploys, when each container was created) as JSON in ``REPORT_HOST``,
and the containers' logs on stdin. The report is printed as JSON; ``--render text`` or
``--render markdown`` turns that JSON into the notification or the published page.

Keep it current: a change that adds a feature or fixes a bug also adds the check or the
number that shows it working on a live porch (CONTRIBUTING.md, "The daily report").
"""

from __future__ import annotations

import argparse
import collections
import datetime
import glob
import json
import math
import os
import re
import sys
import time
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path

from gatekeeper import paging

SCHEMA = 2
HOURS = 24

# What the checks hold the live system to.
NOTIFY_SECONDS = 3.0  # from the visit's classification to the notification sent
DETECTOR_MS = 100.0  # Frigate's inference time
TRANSCRIBE_P90_SECONDS = {"cuda": 3.0, "cpu": 8.0}  # per answer, by Whisper's device
# From the end of the visitor's answer to the reply starting (the conversation engine's
# reply_latency): end-of-speech silence, Whisper, and queueing the reply.
REPLY_P90_SECONDS = {"cuda": 3.5, "cpu": 7.0}
MIN_CAMERA_FPS = 1.0
BLIND_MIN_SECONDS = 600  # a stats line over less than this (a restart) isn't judged
# Own perception logs "stream ended; reconnecting" on each failed read, at most its 30 s
# backoff plus the open's timeout apart while the stream stays down: lines closer than
# this are one outage, and one of BLIND_MIN_SECONDS or more fails camera_watched. From one
# rig: a doorbell's maintenance reboot was under a minute, a run of restarts ~7 min.
OUTAGE_GAP_SECONDS = 120.0
FRIGATE_ERRORS = 50  # outside dropouts: an outage logs the record watchdog every ~20 s
# A camera dropout or restart is a burst of Frigate errors (ffmpeg crashing, the watchdog
# retrying): lines less than DROPOUT_GAP_SECONDS apart, over within DROPOUT_SECONDS. One
# logs about 20 lines; a camera restarting (a doorbell's scheduled maintenance) about 60.
DROPOUT_GAP_SECONDS = 60.0
DROPOUT_SECONDS = 180.0
# A burst this small isn't a dropout (one was 5 lines on the rig): a lone error, such as
# "MQTT disconnected" when a deploy restarts Mosquitto, counts as a line outside them.
DROPOUT_MIN_LINES = 3
MAX_DROPOUTS = 2
# Silent recording hours that pass recording_audio when audio-check.sh restarted Frigate
# and the audio came back (#170): the hour before its hourly check, and one more if the
# deploy lock held it off. From one rig, where a dropout left 1 silent hour each time.
HEALED_SILENT_HOURS = 2
MAX_SKIPPED_SHARE = 0.1  # of the camera's frames that detection drops

# Known, harmless log lines: counted, not listed.
NOISE = [
    re.compile(p)
    for p in (
        r"unauthenticated requests to the HF Hub",
        r"Defaulting repo_id to hexgrad/Kokoro-82M",
        r"NNPACK",
        r"dropout option adds dropout",
        r"weight_norm` is deprecated",
        r"torch\.jit\.script` is deprecated",
        r"Did not detect hwaccel",  # Frigate decodes video on the CPU (config.gpu.yml)
        r"Non-monotonic DTS",  # ffmpeg fixing the timestamps of a stream that came back
        # reolink-aio when the doorbell restarts (weekly maintenance, updates); whether the
        # button is heard again is the doorbell_button check and the Doorbell line.
        r"lost event subscription after [\d.]+ s and failed to reestablish",
        # transformers building AST's features for the knock classifier: its lowest mel
        # filters are narrower than one FFT bin, as the model was trained (knock.py).
        r"At least one mel filter has all zero values",
    )
]

# Gatekeeper's text log format (logs.TEXT_FORMAT).
GATEKEEPER_LINE = re.compile(
    r"^(?P<time>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ (?P<level>[A-Z]+)\s+(?P<logger>\S+) "
    r"\[(?P<event>[^\]]*)\] (?P<message>.*)$"
)
FRIGATE_LINE = re.compile(
    r"^\S+ \S+\s+\[(?P<time>[^\]]+)\]\s+(?P<logger>\S+)\s+(?P<level>[A-Z]+)\s+: (?P<message>.*)$"
)
# faulthandler's report of a native crash (logs.setup_logging enables it): a segfault or
# abort kills the process before Python can log anything else.
FATAL_ERROR = re.compile(r"^Fatal Python error: (?P<message>.*)$")
FATAL_FRAME = re.compile(r'^\s+File "(?P<file>[^"]+)", line (?P<line>\d+) in (?P<func>\S+)')
FATAL_BLOCK = ("Thread 0x", "Current thread 0x", "Extension modules:", "Python runtime state:")
PYTHON_WARNING = re.compile(r"^(?P<file>/\S+\.py):\d+: (?P<category>\w*Warning): (?P<message>.*)$")
WHISPER_LOAD = re.compile(
    r"loading Whisper model: (?P<model>\S+) on (?P<device>\w+) \((?P<compute_type>\w+)\)"
)
WHISPER_FALLBACK = "Whisper couldn't run on the GPU"
TRANSCRIBED = re.compile(
    r"transcribed (?P<audio>[\d.]+) s of audio in (?P<seconds>[\d.]+) s"
    r"(?: \(features (?P<features>[\d.]+) s, model (?P<model>[\d.]+) s; load (?P<load>-?[\d.]+)"
    r"(?:; disk waits (?P<disk_waits>\d+), swap-ins (?P<swap_ins>\d+))?\))?"
)
MADE_UP = "no speech where Whisper heard it"  # interaction: an answer Whisper made up
NOT_TRANSCRIBED = "no speech: not transcribed"  # interaction: a silent turn
TAP_DOWN = "audio tap down; recording a fixed window instead"  # interaction: a turn without it

LEVELS = {"WARNING": 1, "ERROR": 2, "CRITICAL": 3, "TRACEBACK": 3}
ERROR_LEVELS = {"ERROR", "CRITICAL", "TRACEBACK"}
MAX_LOG_KINDS = 20
# Visit outcomes deliberately not greeted: the household (the door zone), and a
# courier's further trips once their delivery was seen.
NOT_GREETED = {"left", "stepped_out", "returned", "delivery_trip"}
# Records in the visit log that aren't visits: those above; the household who went in by
# the door (greeted then stopped) or were recognized by face; the resident's quick
# replies to a visit (quick_reply.py); and packages.
NOT_VISITS = NOT_GREETED | {
    "entered",
    "household",
    "quick_reply",
    "package_delivered",
    "package_picked_up",
}
# face_watch.py's summary of each time someone was on camera.
FACE_WATCH = re.compile(r"face watch: .*?(\d+) face\(s\), best match ([\d.]+)(?P<names>.*)$")
FACE_WATCH_NAME = re.compile(r"; (?P<name>.+?) x(?P<n>\d+)")
# sessions.py: a person's face matched the same name often enough (FACE_MIN_MATCHES).
RECOGNIZED_AS = re.compile(r"person event (?P<event>\S+) recognized as (?P<name>.+)$")
# web.py's lines on changes made on the household faces page, and face_watch.py's on
# capturing faces at the door.
FACES_ENROLLED = re.compile(r"web: enrolled (\d+) face\(s\) for (.+)$")
FACES_DELETED = re.compile(r"web: deleted (\d+) kept face\(s\)")
FACES_FORGOT = re.compile(r"web: forgot (.+)$")
FACES_PURGED = re.compile(r"web: purged every face")
FACES_CAPTURE = re.compile(r"capturing faces at the door for ")
# web.py: the installed app opened from the phone's home screen (its start page).
OPENED_FROM_APP = "web: opened from the home screen"
# live.py: the Live page started (with how long go2rtc took to answer), or go2rtc didn't answer.
LIVE_STARTED = re.compile(
    r"^live view started \((?P<quality>HD|low resolution); "
    r"go2rtc answered in (?P<seconds>[\d.]+) s\)"
)
LIVE_FAILED = re.compile(r"^live view: go2rtc didn't answer for ")
# The settings page (settings_page.py, #154): a save or a forget restarts Gatekeeper on
# purpose (health.restart_when_idle), and app.py says at startup what came from the page.
SETTINGS_SAVED = re.compile(r"web: settings saved \((?P<changed>[^)]*)\); restarting")
SETTINGS_FORGOTTEN = "web: the settings page's settings forgotten"
SETTINGS_RESTART = "restarting to use the settings page's settings"
SETTINGS_IN_USE = re.compile(r"from the settings page: (?P<names>.+)$")
STARTING = re.compile(r"Gatekeeper \S+ starting: ")
# Visit outcomes where the doorbell speaker didn't connect: nobody at the door heard a thing.
SPEAKER_DOWN = {"talkback_failed", "talkback_unavailable"}
# packages.py's log lines.
DOORSTEP_CHECKED = re.compile(r"doorstep checked: (\d+) change")
DOORSTEP_NOT_CHECKED = re.compile(r"doorstep not checked: (.*)$")
DOORSTEP_RETRY = re.compile(r"doorstep not checked yet")
DOORSTEP_SCORE = re.compile(r"doorstep change at .*: package score ([\d.]+) \(before ([\d.]+)\)")
# sessions.py's lines on a person event not greeted (merged, left, returned, ended).
PERSON_EVENT = re.compile(r"person event (?P<id>\S+) (?P<why>.+)$")
# sessions.py's merges on purpose: the same person (a split track), or the household together.
MERGED_ON_PURPOSE = re.compile(
    r"^merged into \S+, who (just left by the door|was just recognized)$"
)
# app.py's lines on when Gatekeeper starts and stops listening for Frigate's events.
GATEKEEPER_STARTING = re.compile(r"^Gatekeeper \S+ starting: ")
GATEKEEPER_STOPPING = re.compile(r"^Gatekeeper stopping ")
MQTT_CONNECTED = re.compile(r"^connected to MQTT ")
MQTT_DISCONNECTED = re.compile(r"^disconnected from MQTT")
# own_perception.py's lines (shadow mode): each person track that ended, and every hour
# how much it looked.
OWN_ON = re.compile(r"^own perception on \((?P<mode>shadow|visits)\)")
OWN_READING = re.compile(r"^own perception reading ")
# recording.py's lines: recording on, each clip written, and each that failed.
RECORDING_ON = re.compile(r"^recording clips to ")
RECORDED = re.compile(
    r"^recorded \S+: (?P<seconds>\d+) s, (?P<people>\d+) person\(s\), (?P<mb>[\d.]+) MB"
)
RECORDING_FAILED = re.compile(r"^recording failed")
# hubname.py's lines: its state at every check, a new certificate, a failure, giving up, and
# a home network whose DNS drops the name.
HUB_NAME = re.compile(
    r"^hub name: (?P<name>\S+) points at (?P<address>\S+); certificate until "
    r"(?P<until>\d{4}-\d\d-\d\d)(?P<staging> \(Let's Encrypt staging\))?$"
)
HUB_NAME_NEW = re.compile(r"^hub name: new certificate for ")
HUB_NAME_FAILED = re.compile(r"^hub name: couldn't ")
HUB_NAME_GAVE_UP = re.compile(r"^hub name: .*; giving up until Gatekeeper restarts$")
HUB_NAME_UNRESOLVED = re.compile(r"^hub name: \S+ doesn't resolve to ")
# logins.Guard's line for each wrong password, from the login page or HTTP Basic.
WRONG_PASSWORD = re.compile(r"^web: a wrong password from (?P<address>\S+) ")
# The relay (tunnel.py, app.py start_tunnel): the tunnel's states, each logged once as it
# changes, the hub's name's route, and Live away from home.
RELAY_UP = re.compile(r"^relay: tunnel up through (?P<relay>\S+)$")
RELAY_OFF = re.compile(
    r"^relay: off(?:: (?P<why>.*?)(?: \(README, Away from home\))?"
    r"| \((?P<service>.*)\); asking again in an hour)$"
)
RELAY_CONNECT_FAILED = re.compile(r"^relay: couldn't connect ")
RELAY_CLOSED = re.compile(r"^relay: the tunnel closed")
RELAY_ROUTE = re.compile(r"^relay: the hub's name points (?P<via>at the relay|home)$")
RELAY_ROUTE_FAILED = re.compile(r"^relay: couldn't point the hub's name ")
RELAY_LIVE = re.compile(r"^relay: Live away from home goes through the relay$")
RELAY_NO_ADDRESS = re.compile(r"^relay: the relay's STUN server didn't give the home's public ")
RELAY_NO_TURN = re.compile(r"^relay: no TURN credentials ")
# A certificate this close to running out isn't being renewed: that's due with a third of its
# life left (30 days of 90, 15 of the 45 Let's Encrypt plans for 2028).
HUB_NAME_MIN_DAYS = 14
# knock.py's hourly line: how many sounds the classifier checked, and the top score.
KNOCK_STATS = re.compile(
    r"^knock listener stats: (?P<checks>\d+) check\(s\) in (?P<seconds>\d+) s, "
    r"top score (?P<top>[\d.]+)"
)
OWN_TRACK = re.compile(
    r"own perception: person track (?P<id>\S+) start=(?P<start>[\d.]+) end=(?P<end>[\d.]+) "
    r"zones=(?P<zones>\S+)(?:.*? best=(?P<best>[\d.]+))?"
)
OWN_STREAM_ENDED = re.compile(r"^own perception: stream ended; reconnecting")
OWN_STATS = re.compile(
    r"own perception stats: (?P<frames>\d+) frames in (?P<seconds>\d+) s, "
    r"(?P<detected>\d+) through the detector \(median (?P<ms>\d+) ms(?: on (?P<device>\w+))?\)"
)
# button.py's lines: each connection to the doorbell (with its firmware), and each time
# the listener stopped (the doorbell restarted, or its push events stopped).
BUTTON_LISTENING = re.compile(r"listening for button presses on .+ \(firmware (?P<firmware>\S+)\)")
BUTTON_STOPPED = re.compile(r"doorbell button listener stopped: (?P<why>.+)$")
# threat.LEVEL_NAMES (this module imports nothing from the package).
LEVEL_NAMES = ("normal", "watch", "suspicious", "urgent")
# A track and a Frigate event this close in time are the same person.
OWN_SLACK_SECONDS = 5.0
# A restart takes a few minutes (loading the models); a stream down for longer than this
# after one is a miss, not the restart.
RESTART_SECONDS = 600.0
# How long after someone left by the door the next person to walk up is listed
# (return_gaps): the data for tuning RETURN_WINDOW_SECONDS.
RETURN_GAP_SECONDS = 30 * 60


def classification(visit: dict) -> str:
    """A visit's classification; one without is a button press, or a visit that never got
    an answer to classify (the speaker didn't connect, a timeout)."""
    if visit.get("classification"):
        return visit["classification"]
    if visit.get("trigger") == "knock":
        return "knocked"
    pressed = visit.get("trigger") == "button" or visit.get("outcome") == "pressed_during_visit"
    return "pressed" if pressed else "unclassified"


def local(ts: float) -> str:
    return datetime.datetime.fromtimestamp(ts).strftime("%a %H:%M")


def visit_start(visit: dict) -> float:
    """When the visit started, from its Frigate event id (or press-<ts>)."""
    try:
        return float(visit["event_id"].removeprefix("press-").split("-")[0])
    except (KeyError, ValueError):
        return visit.get("ts", 0.0)


def return_gaps(visits: list[dict], within: float = RETURN_GAP_SECONDS) -> list[dict]:
    """For each person who left by the door, the next person to walk up within
    ``within``: how many seconds after (between their Frigate events' starts),
    and whether they were greeted or taken to be the household coming back in
    (``returned``) or recognized before their greeting. Doorbell presses always greet,
    so they don't count; nor does someone stepping out of the door and back in
    (``stepped_out``), who isn't walking up."""
    gaps = []
    left_at = None
    for v in sorted(visits, key=visit_start):
        outcome = v.get("outcome")
        if outcome == "left":
            left_at = visit_start(v)
        elif outcome == "stepped_out":
            continue
        elif left_at is not None and v.get("trigger", "person") == "person":
            seconds = visit_start(v) - left_at
            if seconds <= within:
                gaps.append({"seconds": round(seconds), "greeted": greeted(v)})
            left_at = None
    return gaps


def greeted(visit: dict) -> bool:
    """Was this arrival greeted: not taken to be the household coming back, nor
    recognized by face before its greeting."""
    if visit.get("outcome") in ("returned", "delivery_trip"):
        return False
    if visit.get("outcome") == "household":
        return bool((visit.get("details") or {}).get("greeted"))
    return True


def not_listening(lines: list[str]) -> list[tuple[float, float, str]]:
    """When Gatekeeper wasn't listening for Frigate's events, from its log: from stopping
    or starting up (or losing MQTT) to connecting to MQTT. A stretch still open at the end
    of the log runs to the end of time."""
    return down_while(lines, MQTT_CONNECTED, mqtt=True)


def down_while(
    lines: list[str], up: re.Pattern, mqtt: bool = False
) -> list[tuple[float, float, str]]:
    """Stretches from Gatekeeper stopping (or starting, when it didn't log stopping: it
    was killed) to a line matching ``up``, with why; ``mqtt``: losing MQTT starts one too.
    A stretch still open at the end of the log runs to the end of time."""
    gaps, began, why = [], None, ""
    for line in lines:
        if not (m := GATEKEEPER_LINE.match(line)):
            continue
        message = m["message"]
        if GATEKEEPER_STOPPING.match(message):
            began, why = log_time(m["time"]), "not listening (Gatekeeper restarting)"
        elif GATEKEEPER_STARTING.match(message):
            if began is None or why != "not listening (Gatekeeper restarting)":
                began, why = log_time(m["time"]), "not listening yet (Gatekeeper starting)"
        elif mqtt and MQTT_DISCONNECTED.match(message) and began is None:
            began, why = log_time(m["time"]), "not listening (MQTT disconnected)"
        elif up.match(message) and began is not None:
            gaps.append((began, log_time(m["time"]), why))
            began = None
    if began is not None:
        gaps.append((began, math.inf, why))
    return gaps


def log_time(text: str) -> float:
    """A time in Gatekeeper's log (the container's local time)."""
    return datetime.datetime.strptime(text, "%Y-%m-%d %H:%M:%S").timestamp()


def notify_backends(notifications: list[dict], visits: set[str]) -> dict:
    """Each notification backend (ntfy, the app's web push): the visits it notified, and
    its failed attempts. A backend with nobody to send to logs nothing, so isn't here."""
    out: dict[str, dict] = {}
    for n in notifications:
        if not n.get("backend"):  # logged before backends were named
            continue
        b = out.setdefault(n["backend"], {"sent": set(), "failed": 0})
        if not n.get("ok"):
            b["failed"] += 1
        elif n.get("event_id") in visits:
            b["sent"].add(n["event_id"])
    return {
        name: {"sent": len(b["sent"]), "failed": b["failed"]} for name, b in sorted(out.items())
    }


def missed_why(missed: list[dict], lines: list[str], log_start: float | None = None) -> list[dict]:
    """For each porch arrival not greeted: how long Frigate saw the person, and the last
    thing Gatekeeper logged about their event, or why it couldn't have (it started before
    Gatekeeper's log, or while Gatekeeper wasn't listening). None: nothing, e.g. Gatekeeper
    never saw them in a trigger zone."""
    said: dict[str, str] = {}
    for line in lines:
        if (m := GATEKEEPER_LINE.match(line)) and (p := PERSON_EVENT.search(m["message"])):
            said[p["id"]] = p["why"]
    gaps = not_listening(lines)
    out = []
    for e in missed:
        start, end = e["start_time"], e.get("end_time")
        why = said.get(e.get("id", ""))
        if why is None:
            why = next((w for a, b, w in gaps if a <= start <= b), None)
        if why is None and log_start is not None and start < log_start:
            why = "before Gatekeeper's log starts (container recreated)"
        out.append(
            {
                "start": local(start),
                "seconds": round(end - start, 1) if end else None,
                "gatekeeper": why,
            }
        )
    return out


def recognized_info(records: list[dict], lines: list[str]) -> dict:
    """The household recognized by face (``household`` records), and how often the
    face watch saw a face at all (its log lines), for tuning."""
    names = collections.Counter((r.get("details") or {}).get("name") or "?" for r in records)
    watches = [FACE_WATCH.search(line) for line in lines]
    watches = [m for m in watches if m]
    # Watches whose faces matched an enrolled name at least once (over the threshold),
    # and recognitions (FACE_MIN_MATCHES) whose event has no household record: they came
    # after the greeting, or the visitor answered, or (rarely) the event was merged into
    # another's visit.
    matched = collections.Counter(
        n["name"] for m in watches for n in FACE_WATCH_NAME.finditer(m["names"])
    )
    recorded = {r.get("event_id") for r in records}
    no_record = collections.Counter(
        r["name"]
        for line in lines
        if (r := RECOGNIZED_AS.search(line)) and r["event"] not in recorded
    )
    info = {
        "count": len(records),
        "not_greeted": sum(1 for r in records if not (r.get("details") or {}).get("greeted")),
        "stopped": sum(1 for r in records if (r.get("details") or {}).get("greeted")),
        "names": dict(names),
        "watches": len(watches),
        "with_faces": sum(1 for m in watches if int(m.group(1))),
        "best_scores": sorted(
            (float(m.group(2)) for m in watches if int(m.group(1))), reverse=True
        )[:10],
        "matched": dict(matched),
        "no_record": dict(no_record),
    }
    if page := faces_page(lines):
        info["faces_page"] = page
    return info


def settings_page_info(lines: list[str], since: float | None = None) -> dict:
    """What was done on the settings page: saves (and the settings they changed), forgets,
    the restarts they caused (``current``: those since ``since``, the current container's
    start), and the page's settings in use at the last start. Empty if nothing."""
    saved, changed, forgotten, restarts, current = 0, [], 0, 0, 0
    in_use: list[str] = []
    for line in lines:
        if m := SETTINGS_SAVED.search(line):
            saved += 1
            changed += [n for n in m["changed"].split(", ") if n not in ("", "-", *changed)]
        elif SETTINGS_FORGOTTEN in line:
            forgotten += 1
        elif SETTINGS_RESTART in line:
            restarts += 1
            m = GATEKEEPER_LINE.match(line)
            if since is None or (m and log_time(m["time"]) >= since):
                current += 1
        elif m := SETTINGS_IN_USE.search(line):
            in_use = [n.strip() for n in m["names"].split(",") if n.strip()]
        elif STARTING.search(line):
            in_use = []  # a start with nothing from the page logs no "from the settings page"
    page = {
        "saved": saved,
        "changed": changed,
        "forgotten": forgotten,
        "restarts": restarts,
        "in_use": in_use,
    }
    return {**page, "current_restarts": current} if any(page.values()) else {}


def faces_page(lines: list[str]) -> dict:
    """What was done on the household faces page (web.py): faces enrolled per name, kept
    faces deleted, names forgotten, purges, and captures at the door. Empty if nothing."""
    enrolled: collections.Counter[str] = collections.Counter()
    deleted, forgot, purged, captures = 0, [], 0, 0
    for line in lines:
        if m := FACES_ENROLLED.search(line):
            enrolled[m.group(2).strip()] += int(m.group(1))
        elif m := FACES_DELETED.search(line):
            deleted += int(m.group(1))
        elif m := FACES_FORGOT.search(line):
            forgot.append(m.group(1).strip())
        elif FACES_PURGED.search(line):
            purged += 1
        elif FACES_CAPTURE.search(line):
            captures += 1
    page = {
        "enrolled": dict(enrolled),
        "deleted": deleted,
        "forgot": forgot,
        "purged": purged,
        "captures": captures,
    }
    return page if any(page.values()) else {}


def last_before(lines: list[str], since: float, *patterns: re.Pattern) -> list[str]:
    """The last of Gatekeeper's ``lines`` logged before ``since`` whose message one of
    ``patterns`` matches, as a list of at most one: the state the window started in. A
    state line (the doorbell button's listener, own perception's mode) is logged when
    Gatekeeper starts or the state changes, so on a day with no restart it comes before
    the window (daily-report.sh sends them from the container's whole log as ``startup``)."""
    found: list[str] = []
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        if m and any(p.search(m["message"]) for p in patterns) and log_time(m["time"]) < since:
            found = [line]
    return found


def button_before(lines: list[str], since: float) -> list[str]:
    """How the doorbell button's listener began the window, from Gatekeeper's ``lines``
    before ``since``: its last ``listening`` line (with the firmware) and, when it was down
    by then, the ``stopped`` line that began that outage. While it's down, button.py logs a
    stop on every failed reconnect, so the last stop is only the latest retry
    (Gatekeeper#240)."""
    found: list[str] = []
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        if not m or log_time(m["time"]) >= since:
            continue
        if BUTTON_LISTENING.search(m["message"]):
            found = [line]
        elif BUTTON_STOPPED.search(m["message"]) and not any(
            BUTTON_STOPPED.search(GATEKEEPER_LINE.match(x)["message"]) for x in found
        ):
            found.append(line)
    return found


def doorbell_info(lines: list[str]) -> dict | None:
    """The doorbell button's listener (button.py): the firmware it reported on each
    connection (a change is an update), each time it stopped and how long until it was
    listening again, and whether it's listening at the end of the log. None when the log
    has none of it."""
    firmware: list[str] = []
    stops: list[dict] = []
    listening = None
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        if not m:
            continue
        if b := BUTTON_LISTENING.search(m["message"]):
            if not firmware or firmware[-1] != b["firmware"]:
                firmware.append(b["firmware"])
            if stops and stops[-1]["back_minutes"] is None:
                stops[-1]["back_minutes"] = round((log_time(m["time"]) - stops[-1]["at"]) / 60, 1)
            listening = True
        elif b := BUTTON_STOPPED.search(m["message"]):
            # A failed reconnect while it's still down is part of the same stop.
            if listening is not False:
                stops.append({"at": log_time(m["time"]), "why": b["why"], "back_minutes": None})
            listening = False
    if listening is None:
        return None
    return {
        "firmware": firmware,
        "listening": listening,
        "stops": [
            {"at": local(x["at"]), "why": x["why"], "back_minutes": x["back_minutes"]}
            for x in stops
        ],
    }


def knock_stats(lines: list[str], window_start: float | None = None) -> dict:
    """The knock listener's hourly stats in the window: the sounds it checked, the top
    score, and how many hours it logged (0: no stats line, so nothing shows it listening).
    ``top_at``: when the hour with the top score ended (its stats line), so the sound can
    be found and listened to; None when no check scored above 0 or the line has no time.
    ``top_before_window``: that hour began before ``window_start``. The listener's hours
    run from Gatekeeper's start, not the report's, so the window's first stats line also
    covers sounds from before it, such as the previous report's last knock: a top score
    over the threshold on a day with no knock is then not a knock missed.
    ``checked_to``: when the window's last stats line was logged. Sounds after it (up to
    an hour before the report runs) are in neither ``checks`` nor ``top_score``, so a knock
    heard then can score above the top score (#218)."""
    hours = checks = 0
    top, top_at, top_from = 0.0, None, None
    checked_to = None
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        if k := KNOCK_STATS.match(m["message"] if m else line):
            hours += 1
            checks += int(k["checks"])
            if m:
                checked_to = local(log_time(m["time"]))
            if float(k["top"]) > top:
                top = float(k["top"])
                top_at = local(log_time(m["time"])) if m else None
                top_from = log_time(m["time"]) - int(k["seconds"]) if m else None
    return {
        "stats_hours": hours,
        "checks": checks,
        "top_score": top if hours else None,
        "top_at": top_at,
        "checked_to": checked_to,
        "top_before_window": bool(
            window_start is not None and top_from is not None and top_from < window_start
        ),
    }


def recording_info(lines: list[str]) -> dict | None:
    """Gatekeeper's own clips (recording.py) in the window: how many, how long, how big,
    and those that failed. None when it logged nothing (off)."""
    on = clips = seconds = people = failed = 0
    mb = 0.0
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        message = m["message"] if m else line
        if RECORDING_ON.match(message):
            on += 1
        elif r := RECORDED.match(message):
            clips += 1
            seconds += int(r["seconds"])
            people += int(r["people"])
            mb += float(r["mb"])
        elif RECORDING_FAILED.match(message):
            failed += 1
    if not (on or clips or failed):
        return None
    return {
        "clips": clips,
        "minutes": round(seconds / 60, 1),
        "people": people,
        "mb": round(mb),
        "failed": failed,
    }


def wrong_password_info(lines: list[str]) -> dict | None:
    """Wrong passwords given to the web page in the window, and the addresses they came
    from. None when there were none."""
    addresses: dict[str, int] = {}
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        if w := WRONG_PASSWORD.match(m["message"] if m else line):
            addresses[w["address"]] = addresses.get(w["address"], 0) + 1
    if not addresses:
        return None
    return {"count": sum(addresses.values()), "addresses": addresses}


def live_info(lines: list[str]) -> dict | None:
    """The Live page in the window (live.py): how many times it started (HD apart), how
    long go2rtc took to answer (median and max), and how many starts failed. None when
    nobody opened it."""
    seconds: list[float] = []
    hd = failed = 0
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        message = m["message"] if m else line
        if started := LIVE_STARTED.match(message):
            seconds.append(float(started["seconds"]))
            hd += started["quality"] == "HD"
        elif LIVE_FAILED.match(message):
            failed += 1
    if not seconds and not failed:
        return None
    return {
        "started": len(seconds),
        "hd": hd,
        "answer_median": round(percentile(seconds, 0.5), 2) if seconds else None,
        "answer_max": round(max(seconds), 2) if seconds else None,
        "failed": failed,
    }


def hub_name_info(lines: list[str], now: float) -> dict | None:
    """The hub's own name (hubname.py) in the window: its last state (the name, the address
    it points at, the day its certificate runs out and the days left), new certificates,
    failed tries, giving up, and whether the home network's DNS dropped the name. None when
    it logged nothing (off)."""
    info: dict = {
        "name": None,
        "address": None,
        "until": None,
        "days_left": None,
        "staging": False,
        "new_certificates": 0,
        "failures": 0,
        "gave_up": False,
        "dns_drops_it": False,
    }
    seen = False
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        message = m["message"] if m else line
        if not message.startswith("hub name: "):
            continue
        seen = True
        if h := HUB_NAME.match(message):
            until = datetime.datetime.strptime(h["until"], "%Y-%m-%d").replace(tzinfo=datetime.UTC)
            info.update(
                name=h["name"],
                address=h["address"],
                until=h["until"],
                days_left=int((until.timestamp() - now) // 86400),
                staging=bool(h["staging"]),
            )
        elif HUB_NAME_NEW.match(message):
            info["new_certificates"] += 1
        elif HUB_NAME_FAILED.match(message):
            info["failures"] += 1
        elif HUB_NAME_GAVE_UP.match(message):
            info["gave_up"] = True
        elif HUB_NAME_UNRESOLVED.match(message):
            info["dns_drops_it"] = True
    return info if seen else None


def relay_info(lines: list[str], before: list[str] = ()) -> dict | None:
    """The web page away from home through the relay (tunnel.py) in the window: its last
    state (``up``, ``off`` with ``why``, ``failing``), how many times the tunnel came up,
    closed or couldn't connect, where the hub's name last pointed (``relay``/``home``) and
    failed route updates, and Live away from home (``through the relay``, ``no public
    address``) with its TURN refusals. None when it logged nothing.

    tunnel.py logs its state and route only when they change, so on a quiet day they come
    before the window: ``before`` (from ``last_before()``) is how the day began, giving the
    state and route only, not counted as the day's ups or closes (Gatekeeper#236)."""
    info: dict = {
        "state": None,
        "relay": None,
        "why": None,
        "ups": 0,
        "closed": 0,
        "connect_failures": 0,
        "route": None,
        "route_failures": 0,
        "live": None,
        "turn_failures": 0,
    }
    seen = False
    for line in before:
        m = GATEKEEPER_LINE.match(line)
        message = m["message"] if m else line
        if u := RELAY_UP.match(message):
            info.update(state="up", relay=u["relay"], why=None)
        elif o := RELAY_OFF.match(message):
            info.update(state="off", why=o["why"] or o["service"])
        elif RELAY_CONNECT_FAILED.match(message) or RELAY_CLOSED.match(message):
            info["state"] = "failing"
        elif r := RELAY_ROUTE.match(message):
            info["route"] = "relay" if r["via"] == "at the relay" else "home"
        else:
            continue
        seen = True
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        message = m["message"] if m else line
        if not message.startswith("relay: "):
            continue
        seen = True
        if u := RELAY_UP.match(message):
            info.update(state="up", relay=u["relay"], why=None)
            info["ups"] += 1
        elif o := RELAY_OFF.match(message):
            info.update(state="off", why=o["why"] or o["service"])
        elif RELAY_CONNECT_FAILED.match(message):
            info["state"] = "failing"
            info["connect_failures"] += 1
        elif RELAY_CLOSED.match(message):
            info["state"] = "failing"
            info["closed"] += 1
        elif r := RELAY_ROUTE.match(message):
            info["route"] = "relay" if r["via"] == "at the relay" else "home"
        elif RELAY_ROUTE_FAILED.match(message):
            info["route_failures"] += 1
        elif RELAY_LIVE.match(message):
            info["live"] = "through the relay"
        elif RELAY_NO_ADDRESS.match(message):
            info["live"] = "no public address"
        elif RELAY_NO_TURN.match(message):
            info["turn_failures"] += 1
    return info if seen else None


def relay_text(relay: dict) -> str:
    """The report's *Relay* line."""
    state = {
        "up": f"tunnel up through {relay['relay']}",
        "off": f"off ({relay['why']})",
        "failing": "tunnel down, connecting again",
    }.get(relay["state"], "no tunnel state logged")
    extra = [
        f"up {relay['ups']} time(s)" if relay["ups"] > 1 else "",
        f"closed {relay['closed']} time(s)" if relay["closed"] else "",
        f"couldn't connect {relay['connect_failures']} time(s)"
        if relay["connect_failures"]
        else "",
        "the hub's name points at the relay"
        if relay["route"] == "relay"
        else "the hub's name points home"
        if relay["route"] == "home"
        else "",
        f"{relay['route_failures']} failed route update(s)" if relay["route_failures"] else "",
        "Live away from home goes through the relay"
        if relay["live"] == "through the relay"
        else "Live away from home: no public address from the relay's STUN server"
        if relay["live"] == "no public address"
        else "",
        f"TURN refused {relay['turn_failures']} time(s)" if relay["turn_failures"] else "",
    ]
    return f"Relay: {state}" + "".join(f"; {x}" for x in extra if x)


def own_perception_info(
    arrivals: list[dict],
    lines: list[str],
    zones: list[str],
    now: float,
    window_start: float = 0.0,
    visits_since: float | None = None,
    visits: list[dict] | None = None,
    mode: str = "shadow",
) -> dict | None:
    """Our own perception in shadow mode next to Frigate (own_perception.py): of Frigate's
    porch arrivals since it started, those it saw in the same zones, saw elsewhere, or
    missed; its porch tracks Frigate had no arrival for; and how much it looked. With
    ``visits_since`` (it starts the visits since then), ``missed_visits`` counts the
    misses since then: arrivals nobody greeted. ``visits`` (the window's visit records)
    say which of the extra tracks started a visit: a track's id is its visit's event id.
    ``mode``: what it was doing when the window began (its last "on" line before it), until
    an "on" line in ``lines`` says otherwise. None when it logged nothing (off)."""
    started, tracks = None, []
    stats: list[dict] = []
    stream_ended: list[float] = []
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        message = m["message"] if m else line
        if m and OWN_STREAM_ENDED.match(message):
            stream_ended.append(log_time(m["time"]))
        elif on := OWN_ON.match(message):
            mode = on["mode"]  # the last: it starts the visits since a restart, say
            if started is None and m:
                started = log_time(m["time"])
        elif t := OWN_TRACK.search(message):
            zones_seen = set() if t["zones"] == "-" else set(t["zones"].split(","))
            best = float(t["best"]) if t["best"] else None
            tracks.append((float(t["start"]), float(t["end"]), zones_seen, t["id"], best))
        elif st := OWN_STATS.search(message):
            stats.append({k: v if k == "device" else int(v) for k, v in st.groupdict().items()})
            if m:  # it ran for the hour before this line
                stats[-1]["from"] = log_time(m["time"]) - stats[-1]["seconds"]
    if started is None and not tracks and not stats:
        return None

    def in_zone(seen: set[str]) -> bool:
        return bool(seen & set(zones)) if zones else True

    def near(a0: float, a1: float, b0: float, b1: float) -> bool:
        return a0 - OWN_SLACK_SECONDS <= b1 and b0 - OWN_SLACK_SECONDS <= a1

    # Arrivals from the first sign it was running: its first track or hour of stats may
    # come before the first "on" line in the log (a deploy restarted it later in the day).
    since = min(
        [x for x in (started,) if x is not None]
        + [t[0] for t in tracks]
        + [st["from"] for st in stats if "from" in st],
        default=now,
    )
    since = max(since, window_start)  # the first stats line covers the hour before it
    # (Frigate sees someone a moment before a track starts: the same slack as matching.)
    compared = [e for e in arrivals if e["start_time"] >= since - OWN_SLACK_SECONDS]
    # Gatekeeper restarting (a deploy, say): from stopping to reading the stream again.
    down = down_while(lines, OWN_READING)
    seen, elsewhere, missed, restarting = [], [], [], []
    elsewhere_tracks: list[list] = []
    for e in compared:
        start, end = e["start_time"], e.get("end_time") or now
        overlapping = [t for t in tracks if near(start, end, t[0], t[1])]
        if any(in_zone(t[2]) for t in overlapping):
            seen.append(e)
        elif overlapping:
            elsewhere.append(e)
            elsewhere_tracks.append(overlapping)
        elif any(a <= start <= min(b, a + RESTART_SECONDS) for a, b, _ in down):
            restarting.append(e)
        else:
            missed.append(e)
    extra = [
        t
        for t in tracks
        if in_zone(t[2])
        and not any(near(e["start_time"], e.get("end_time") or now, t[0], t[1]) for e in arrivals)
    ]
    outcomes = {
        str(v["event_id"]): v.get("outcome") or "visit"
        for v in visits or []
        if v.get("event_id")
        and v.get("outcome") not in {"quick_reply", "package_delivered", "package_picked_up"}
    }
    # Per device, in the order it ran on: a day can have both (the GPU arriving with a
    # deploy, or falling back to the CPU). Lines from before the device was logged were
    # all on the CPU.
    devices: dict[str, list[dict]] = {}
    for st in stats:
        devices.setdefault(st.get("device") or "cpu", []).append(st)
    return {
        "mode": mode,
        "since": local(since),
        "arrivals": len(compared),
        "seen": len(seen),
        "seen_elsewhere": [local(e["start_time"]) for e in elsewhere],
        # Its tracks then stayed out of the trigger zones, so with PERCEPTION=own they
        # started no visit: which zones they saw, and any visit one did start (#197).
        "elsewhere_near": [
            {
                "at": local(e["start_time"]),
                "seconds": round(e["end_time"] - e["start_time"], 1) if e.get("end_time") else None,
                "zones": sorted(set().union(*(t[2] for t in near_tracks))),
                "visits": [outcomes[t[3]] for t in near_tracks if t[3] in outcomes],
            }
            for e, near_tracks in zip(elsewhere, elsewhere_tracks, strict=True)
        ],
        "missed": [local(e["start_time"]) for e in missed],
        # How close it came to each miss: someone just greeted whose track ended a few
        # seconds before Frigate's event, or nobody near at all (#193).
        "missed_near": [nearest_track(e, tracks, now, in_zone, outcomes) for e in missed],
        "missed_visits": None
        if visits_since is None
        else sum(e["start_time"] >= visits_since - OWN_SLACK_SECONDS for e in missed),
        "restarting": [local(e["start_time"]) for e in restarting],
        "tracks": len(tracks),
        "extra": [local(t[0]) for t in extra],
        # With PERCEPTION=own such a track starts a visit: its score and length help tell a
        # false detection from someone Frigate missed (#148).
        "extra_tracks": [
            {
                "at": local(t[0]),
                "seconds": round(t[1] - t[0], 1),
                "best": t[4],
                "visit": outcomes.get(t[3]),
            }
            for t in extra
        ],
        "frames": sum(st["frames"] for st in stats),
        "detected": sum(st["detected"] for st in stats),
        "devices": [device_stats(name, hours) for name, hours in devices.items()],
        "device": (stats[-1].get("device") or "cpu") if stats else None,
        "blind": blind_hours(stats, window_start),
        "outages": stream_outages(stream_ended, window_start),
    }


def outages_text(outages: list[dict]) -> str:
    """``stream_outages``' stretches: "36 min (Mon 09:00 to 09:36)", joined by "; "."""
    parts = []
    for o in outages:
        same_day = o["to"].split()[0] == o["from"].split()[0]
        to = o["to"].split()[-1] if same_day else o["to"]
        parts.append(f"{o['minutes']} min ({o['from']} to {to})")
    return "; ".join(parts)


def nearest_track(arrival: dict, tracks: list, now: float, in_zone, outcomes: dict) -> dict:
    """For one of Frigate's porch arrivals own perception missed: how long Frigate saw the
    person, and own perception's nearest track: how many seconds before Frigate's event it
    ended (``when`` "before") or after it ended that the track started ("after"), whether
    it was in a trigger zone, and the visit it started (its outcome), if any. ``track``
    None: it had no track at all."""
    start, end = arrival["start_time"], arrival.get("end_time") or now
    out: dict = {
        "at": local(start),
        "seconds": round(end - start, 1) if arrival.get("end_time") else None,
        "track": None,
    }
    best = None
    for t0, t1, zones_seen, track_id, _ in tracks:
        if t1 < start:
            gap, when = start - t1, "before"
        elif t0 > end:
            gap, when = t0 - end, "after"
        else:
            gap, when = 0.0, "during"
        if best is None or gap < best[0]:
            best = (gap, when, in_zone(zones_seen), outcomes.get(track_id))
    if best is not None:
        gap, when, zone, visit = best
        out["track"] = {"gap": round(gap, 1), "when": when, "in_zone": zone, "visit": visit}
    return out


def elsewhere_text(own: dict) -> str:
    """The arrivals it saw elsewhere, for the Own perception line: each one's time, Frigate's
    length, the zones its tracks saw and any visit they started (reports from before #197
    have the number only)."""
    near = own.get("elsewhere_near")
    if near is None:
        return f"{len(own['seen_elsewhere'])} elsewhere"
    parts = []
    for x in near:
        about = [f"Frigate {x['seconds']:g} s"] if x["seconds"] is not None else []
        zones = ", ".join(x["zones"])
        about.append(f"track in {zones}" if zones else "track in no zone")
        about.append(f"visit: {', '.join(x['visits'])}" if x["visits"] else "no visit")
        parts.append(f"{x['at']}: {'; '.join(about)}")
    return f"{len(near)} elsewhere ({', '.join(parts)})"


def missed_near_text(own: dict) -> str:
    """The misses for the Own perception line, each with Frigate's length and the nearest
    track (reports from before #193 have the times only)."""
    near = own.get("missed_near")
    if near is None:
        return ", ".join(own["missed"])
    parts = []
    for m in near:
        about = [f"Frigate {m['seconds']:g} s"] if m["seconds"] is not None else []
        t = m["track"]
        if t is None:
            about.append("no track of its own")
        else:
            where = "" if t["in_zone"] else " outside the zone"
            if t["when"] == "before":
                about.append(f"nearest track{where} ended {t['gap']:g} s before")
            elif t["when"] == "after":
                about.append(f"nearest track{where} started {t['gap']:g} s after")
            else:
                about.append(f"a track{where} at the same time")
            if t["visit"]:
                about.append(f"visit: {t['visit']}")
        parts.append(f"{m['at']} ({'; '.join(about)})")
    return ", ".join(parts)


def extra_tracks_text(own: dict, most: int = 10) -> str:
    """The porch tracks Frigate didn't have, for the Own perception line: how many started
    a visit, then each one's time, best score and length (reports from before #148 have
    the times only)."""
    tracks = own.get("extra_tracks")
    if tracks is None:
        return ", ".join(own["extra"][:most])
    started = sum(t["visit"] is not None for t in tracks)
    parts = []
    for t in tracks[:most]:
        about = ([f"{t['best']:.2f}"] if t["best"] is not None else []) + [f"{t['seconds']:g} s"]
        if t["visit"]:
            about.append(f"visit: {t['visit']}")
        parts.append(f"{t['at']} {', '.join(about)}")
    return (f"{started} started a visit: " if started else "") + "; ".join(parts)


def blind_hours(stats: list[dict], window_start: float = 0.0) -> list[str]:
    """The ends of own perception's stats hours in which it read under ``MIN_CAMERA_FPS``
    on average: the camera's stream was down (or never came), so nobody at the door could
    be seen. Stats lines keep coming while the stream is down, so the day's hours look
    full; only the frames show it. An outage shorter than a stats hour isn't caught."""
    out = []
    for st in stats:
        if "from" not in st or st["from"] + st["seconds"] <= window_start:
            continue
        if st["seconds"] >= BLIND_MIN_SECONDS and st["frames"] < MIN_CAMERA_FPS * st["seconds"]:
            out.append(local(st["from"] + st["seconds"]))
    return out


def stream_outages(times: list[float], window_start: float = 0.0) -> list[dict]:
    """Stretches in which own perception's stream stayed down: its "stream ended;
    reconnecting" lines (``times``) less than ``OUTAGE_GAP_SECONDS`` apart, from the first
    to the last, lasting ``BLIND_MIN_SECONDS`` or more. These catch an outage shorter than
    the stats hour that ``blind_hours`` judges. Each: start, end (local), minutes."""
    runs: list[list[float]] = []
    for t in sorted(t for t in times if t >= window_start):
        if runs and t - runs[-1][-1] < OUTAGE_GAP_SECONDS:
            runs[-1].append(t)
        else:
            runs.append([t])
    return [
        {"from": local(r[0]), "to": local(r[-1]), "minutes": round((r[-1] - r[0]) / 60)}
        for r in runs
        if r[-1] - r[0] >= BLIND_MIN_SECONDS
    ]


def own_arrivals(lines: list[str], zones: list[str], since: float) -> tuple[list[dict], float]:
    """Own perception's tracks in the trigger zones (``zones``; any, if none) since it
    started the visits (``since``, the window's start, or the switch from Frigate if that
    came later), as arrivals like Frigate's events; and that time."""
    shadow, switched = False, None
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        if m and (on := OWN_ON.match(m["message"])):
            if on["mode"] == "shadow":  # Frigate started the visits until a restart
                shadow, switched = True, None
            elif switched is None:
                switched = log_time(m["time"])
    if shadow and switched is not None:
        since = max(since, switched)
    out = []
    for line in lines:
        m = GATEKEEPER_LINE.match(line)
        if not (t := OWN_TRACK.search(m["message"] if m else line)):
            continue
        seen = set() if t["zones"] == "-" else set(t["zones"].split(","))
        if float(t["start"]) >= since and (seen & set(zones) if zones else True):
            out.append(
                {"id": t["id"], "start_time": float(t["start"]), "end_time": float(t["end"])}
            )
    return out, since


def device_stats(device: str, hours: list[dict]) -> dict:
    """Own perception's hourly stats lines on one device, together."""
    busy = sorted(st["ms"] for st in hours if st["detected"])  # hours the detector ran
    seconds = sum(st["seconds"] for st in hours)
    return {
        "device": device,
        "hours": round(seconds / 3600, 1),
        "fps": round(sum(st["frames"] for st in hours) / seconds, 1) if seconds else None,
        "detector_ms": busy[len(busy) // 2] if busy else None,
    }


def gatekeepers_call(record: dict) -> str:
    """What Gatekeeper made of a visit, in one word: its outcome, or for a visit that ran,
    what it classified (no_response, likely_delivery, ...)."""
    if not record.get("outcome"):
        return "?"  # the visit is older than the log
    if record["outcome"] == "completed":
        return record.get("flow") or record.get("classification") or "completed"
    return record["outcome"]


def line_info(visits: list[dict], kind: str) -> dict[str, dict[str, int]]:
    """Each of Gatekeeper's ``kind`` lines ("greeting", "no_answer"; by phrase key): how
    often it was said, and how often the visitor then answered: which ones get people
    talking."""
    out: dict[str, dict[str, int]] = {}
    for v in visits:
        for turn in v.get("dialogue") or []:
            key = str(turn.get("asked", ""))
            if key == kind or key.startswith(f"{kind}_"):
                line = out.setdefault(key, {"said": 0, "answered": 0})
                line["said"] += 1
                line["answered"] += bool(turn.get("heard"))
    return out


# The owner's labels that are deliveries (visits.LABELS).
DELIVERY_LABELS = {"amazon", "ups", "fedex", "usps", "dhl", "courier", "food", "groceries"}


def deploy_text(deploy: dict) -> str:
    """One deploy for the Deploys line, with the pull requests it took: several merged
    within a minute or two go live in one deploy named after the last of them."""
    text = f"{deploy.get('to', '')[:7]} {deploy.get('result')}"
    if prs := deploy.get("prs"):
        text += " (" + ", ".join(f"#{n}" for n in prs) + ")"
    return text


def delivery_guess_info(guesses: dict, labels: dict, since: float) -> dict | None:
    """Gatekeeper's delivery guesses: how many it made in the window, and how often they
    agree with the owner's labels so far (all of them: labels come slowly). None without
    any guesses. ``delivery_visits`` lists the window's visits guessed a delivery, by the
    visit's start, and whether a package was seen on it (Gatekeeper#256)."""
    if not guesses:
        return None
    window = {eid: g for eid, g in guesses.items() if g.get("at", 0) >= since}
    called = sorted(
        (visit_start({"event_id": eid}), g)
        for eid, g in window.items()
        if g.get("guess") == "delivery"
    )
    out = {
        "guessed": len(window),
        "deliveries_guessed": len(called),
        "delivery_visits": [
            {
                "at": local(start) if start else "?",
                "package": bool((g.get("features") or {}).get("package_left")),
            }
            for start, g in called
        ],
        "deliveries": {"right": 0, "of": 0},
        "others": {"right": 0, "of": 0},
    }
    for eid, g in guesses.items():
        label = (labels.get(eid) or {}).get("label")
        if not label:
            continue
        kind = "deliveries" if label in DELIVERY_LABELS else "others"
        out[kind]["of"] += 1
        out[kind]["right"] += (g.get("guess") == "delivery") == (kind == "deliveries")
    return out


# Gatekeeper's classifications, and the owner's labels (visits.LABELS), as the conversation
# model's kinds of visit. "Said why they came" is a guest or unclear; the household and
# "someone else" aren't compared.
CLASSIFICATION_KINDS = {
    "likely_delivery": ("delivery",),
    "solicitor": ("solicitor",),
    "service_visit": ("service",),
    "civic": ("civic",),
    "law_enforcement": ("law_enforcement",),
    "emergency": ("emergency",),
    "trick_or_treat": ("trick_or_treat",),
    "no_response": ("nothing",),
    "cooperative_other": ("guest", "unclear"),
}
LABEL_KINDS = {
    **{label: ("delivery",) for label in DELIVERY_LABELS},
    "guest": ("guest",),
    "neighbor": ("guest",),
    "service": ("service",),
    "solicitor": ("solicitor", "civic"),
    "official": ("law_enforcement", "civic"),
    "nobody": ("nothing",),
}


def conversation_model_info(answers: dict, visits: list[dict], labels: dict) -> dict:
    """The conversation model in shadow (conversation_model.py) on the window's visits: how
    many it answered; how often its kind of visit, at the turn Gatekeeper classified (the
    first the visitor spoke in), agrees with Gatekeeper's and with the owner's labels; how
    often it would have warned, by threat.py's level for the same visit; the house rules its
    lines would have broken; how long it took. Counts only: what it said stays on the
    Visits page."""
    out = {
        "visits": 0,
        "errors": 0,
        "turns": 0,
        "unusable": 0,
        "models": collections.Counter(),
        "agrees": {"right": 0, "of": 0},
        "labels_agree": {"right": 0, "of": 0},
        "would_warn": collections.Counter(),  # by threat level
        "warned": [],  # the visits it would have warned: when, and how they ended
        "suspicious_not_warned": 0,
        "broken": collections.Counter(),  # lines, by rule
        # With its vision file: pictures it described, and couldn't.
        "camera": {"described": 0, "not": 0},
        # Turns asked while its server was down or loading: how many, and the longest wait.
        # Their ``seconds`` leave the wait out.
        "waited": {"turns": 0, "max_seconds": 0.0},
    }
    seconds, slowest = [], 0.0
    for v in visits:
        eid = str(v.get("event_id", ""))
        if not (answer := answers.get(eid)):
            continue
        out["visits"] += 1
        if answer.get("error"):
            out["errors"] += 1
            continue
        if answer.get("camera"):
            out["camera"]["described"] += 1
        elif "camera" in answer or answer.get("camera_error"):
            out["camera"]["not"] += 1
        out["models"][answer.get("model") or "?"] += 1
        turns = answer.get("turns") or []
        usable = [t for t in turns if "kind" in t]
        out["turns"] += len(turns)
        out["unusable"] += len(turns) - len(usable)
        for t in turns:
            if waited := t.get("waited"):
                out["waited"]["turns"] += 1
                out["waited"]["max_seconds"] = max(out["waited"]["max_seconds"], waited)
        for t in usable:
            for rule in sorted({b.split(":")[0] for b in t.get("broken") or []}):
                out["broken"][rule] += 1
            seconds.append(t.get("seconds") or 0.0)
            # The slowest turn's waits on the disk (Gatekeeper#142), when it counted them.
            if "disk_waits" in t and seconds[-1] >= slowest:
                slowest = seconds[-1]
                out["slowest_disk"] = {k: t[k] for k in ("disk_waits", "swap_ins")}
        dialogue = v.get("dialogue") or []
        n = next((n for n, d in enumerate(dialogue) if d.get("heard")), 0)
        if n < len(turns) and "kind" in (main := turns[n]):
            if kinds := CLASSIFICATION_KINDS.get(str(v.get("classification"))):
                out["agrees"]["of"] += 1
                out["agrees"]["right"] += main["kind"] in kinds
            if kinds := LABEL_KINDS.get(str((labels.get(eid) or {}).get("label"))):
                out["labels_agree"]["of"] += 1
                out["labels_agree"]["right"] += main["kind"] in kinds
        level = ((v.get("details") or {}).get("threat") or {}).get("level", 0)
        if any(t["action"] == "warn" for t in usable):
            out["would_warn"][level] += 1
            ended = v.get("classification") or v.get("outcome") or "?"
            out["warned"].append(f"{local(visit_start(v))} ({ended})")
        elif level >= 2:
            out["suspicious_not_warned"] += 1
    seconds.sort()
    out["median_seconds"] = seconds[len(seconds) // 2] if seconds else None
    out["max_seconds"] = seconds[-1] if seconds else None
    for key in ("models", "would_warn", "broken"):
        out[key] = dict(out[key])
    return out


def threat_info(visits: list[dict]) -> dict:
    """The visits threat.py found signs in (THREAT_LEVELS): how many at each level, which
    signs, and how many Gatekeeper acted on (the rest were in shadow, or an emergency or
    officers, which keep their own conversation)."""
    found = [(v.get("details") or {}).get("threat") for v in visits]
    found = [t for t in found if t]
    return {
        "visits": len(found),
        "levels": dict(collections.Counter(t["level"] for t in found)),
        "signs": dict(collections.Counter(s for t in found for s in t.get("signs", []))),
        "acted": sum(1 for t in found if t.get("acted")),
        "at": [local(v.get("ts", 0)) for v in visits if (v.get("details") or {}).get("threat")],
    }


def label_info(labelled: list[dict]) -> dict:
    """The owner's labels (Visits page) added in the window, each with what Gatekeeper
    made of those visits: where it got them wrong."""
    out: dict[str, dict[str, int]] = {}
    for r in labelled:
        calls = out.setdefault(r["label"], {})
        calls[gatekeepers_call(r)] = calls.get(gatekeepers_call(r), 0) + 1
    return out


def label_face_disputes(labelled: list[dict]) -> list[dict]:
    """Labels added in the window on visits Gatekeeper took for an enrolled person (a
    ``household`` record) where the owner said otherwise: a possible false face match, the
    worst mistake face recognition can make. Each with the visit's start, the name it
    recognized and the owner's label, so the reviewer can find the visit and its snapshot."""
    return [
        {
            "at": local(visit_start(r)),
            "name": (r.get("details") or {}).get("name", ""),
            "label": r["label"],
        }
        for r in labelled
        if r.get("outcome") == "household" and r["label"] != "household"
    ]


def utc_timestamp(iso: str) -> float | None:
    """A UTC time from ``docker inspect`` (``2026-10-14T01:36``, maybe with seconds)."""
    try:
        return datetime.datetime.fromisoformat(iso[:19]).replace(tzinfo=datetime.UTC).timestamp()
    except (TypeError, ValueError):
        return None


# audio-check.sh's lines in rig.log (ISO time, then what it did), by what they mean.
AUDIO_CHECK = {
    "recordings silent, restarting Frigate": "restarted",
    "recordings have audio again": "audio_back",
    "recordings silent, alerting": "alerted",
    "recordings silent; a deploy or the report held the lock": "lock_busy",
}


def audio_check_info(lines: list[str], since: float) -> dict:
    """What ``audio-check.sh`` did since ``since``: when it restarted Frigate, how often
    that brought the audio back, when it alerted, and how often the lock was busy."""
    info: dict = {"restarted": [], "audio_back": 0, "alerted": [], "lock_busy": 0}
    for line in lines:
        stamp, _, message = line.strip().partition(" ")
        try:
            ts = datetime.datetime.fromisoformat(stamp).timestamp()
        except ValueError:
            continue
        kind = next((k for text, k in AUDIO_CHECK.items() if message.startswith(text)), None)
        if ts < since or kind is None:
            continue
        if isinstance(info[kind], list):
            info[kind].append(local(ts))
        else:
            info[kind] += 1
    return info


def knock_text(knock: dict) -> str:
    """One knock on the *Knocks heard* line: its time, score, and where it was heard."""
    text = knock["at"]
    if knock.get("score") is not None:
        text += f" {knock['score']:.2f}"
    where = [
        "nobody on camera" if not knock.get("on_camera") else "",
        "during a visit" if knock.get("in_visit") else "",
    ]
    if where := [w for w in where if w]:
        text += f" ({', '.join(where)})"
    return text


def percentile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[max(0, math.ceil(share * len(ordered)) - 1)]


# Logs ------------------------------------------------------------------------------


def split_sources(text: str) -> dict[str, list[str]]:
    """The logs as ``### <source>`` sections (docker logs of each container)."""
    sources: dict[str, list[str]] = {}
    current = None
    for line in text.splitlines():
        if line.startswith("### "):
            current = sources.setdefault(line[4:].strip(), [])
        elif current is not None:
            current.append(line)
    return sources


def log_events(lines: list[str]) -> list[dict]:
    """Warnings, errors and tracebacks in a container's log. A traceback right after an
    error line (``log.exception``) belongs to it. A traceback or native crash on its own
    has no time of its own: it gets the time of the last line before it that had one."""
    events: list[dict] = []
    last_line = -2
    last_time = ""
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("Traceback (most recent call last):"):
            start = i
            i += 1
            frames = []
            while i < len(lines) and lines[i][:1] in (" ", "\t"):
                if lines[i].lstrip().startswith("File "):
                    frames.append(lines[i].strip())
                i += 1
            exception = lines[i].strip() if i < len(lines) else "?"
            i += 1
            where = frames[-1] if frames else ""
            if events and last_line == start - 1 and events[-1]["exception"] is None:
                events[-1]["exception"] = exception
                events[-1]["where"] = where
            else:
                events.append(_event("TRACEBACK", "python", exception, last_time, exception, where))
            continue
        if m := FATAL_ERROR.match(line):
            # Then each thread's stack, most recent call first; the crashing one is the
            # "Current thread". The block ends at a line that isn't part of it.
            i += 1
            where, current = "", False
            while i < len(lines) and (
                not lines[i].strip() or lines[i][:1] == " " or lines[i].startswith(FATAL_BLOCK)
            ):
                if lines[i].startswith("Current thread"):
                    current = True
                elif current and not where and (f := FATAL_FRAME.match(lines[i])):
                    where = f'File "{f["file"]}", line {f["line"]} in {f["func"]}'
                i += 1
            message = f"Fatal Python error: {m['message'].strip()}"
            events.append(_event("CRITICAL", "python", message, last_time, None, where))
            continue
        if m := GATEKEEPER_LINE.match(line) or FRIGATE_LINE.match(line):
            level, logger, message, time_ = m["level"], m["logger"], m["message"], m["time"]
            last_time = time_
        elif m := PYTHON_WARNING.match(line):
            level, logger = "WARNING", "python"
            message, time_ = f"{m['category']}: {m['message']} ({m['file']})", ""
        else:
            i += 1
            continue
        if level in LEVELS:
            events.append(_event(level, logger, message, time_))
            i, events[-1]["where"] = stack_after(lines, i + 1)
            last_line = i - 1
            continue
        i += 1
    return events


def stack_after(lines: list[str], i: int) -> tuple[int, str]:
    """A stack logged after a message (``traceback.format_stack``: a stall saying where
    it's stuck; ``health.thread_stacks``: ``-- <thread>`` before each): its innermost
    frame, or each thread's, and the line after it."""
    threads: list[list[str]] = []
    while i < len(lines) and (lines[i][:1] in (" ", "\t") or lines[i].startswith("-- ")):
        if lines[i].startswith("-- "):
            threads.append([lines[i][3:].strip(), ""])
        elif lines[i].lstrip().startswith("File "):
            if not threads:
                threads.append(["", ""])
            threads[-1][1] = lines[i].strip()
        i += 1
    return i, "; ".join(f"{name}: {frame}" if name else frame for name, frame in threads if frame)


def _event(level, logger, message, time_, exception=None, where="") -> dict:
    return {
        "level": level,
        "logger": logger,
        "message": message,
        "time": time_,
        "exception": exception,
        "where": where,
    }


def normalize(message: str) -> str:
    """A log message without the parts that change each time: addresses, numbers, ids."""
    message = re.sub(r"0x[0-9a-fA-F]+", "0x?", message)
    message = re.sub(r"\[[\d.]+-\w+\]", "[id]", message)
    return re.sub(r"\d+(\.\d+)?", "N", message)[:200]


def frigate_dropouts(lines: list[str]) -> tuple[int, int]:
    """Frigate's error lines (but NOISE) as camera dropouts, the short bursts, and the
    number of error lines outside them (a long outage's, or lines with no time)."""
    times, other = [], 0
    for e in log_events(lines):
        if e["level"] not in ERROR_LEVELS or any(p.search(e["message"]) for p in NOISE):
            continue
        try:
            times.append(log_time(e["time"]))
        except ValueError:
            other += 1
    times.sort()
    bursts: list[list[float]] = []
    for t in times:
        if bursts and t - bursts[-1][-1] < DROPOUT_GAP_SECONDS:
            bursts[-1].append(t)
        else:
            bursts.append([t])
    dropouts = [
        b for b in bursts if len(b) >= DROPOUT_MIN_LINES and b[-1] - b[0] <= DROPOUT_SECONDS
    ]
    other += sum(len(b) for b in bursts) - sum(len(b) for b in dropouts)
    return len(dropouts), other


def summarize_logs(text: str) -> dict:
    """Warnings and errors per container, grouped by kind, most severe and frequent first."""
    out: dict = {"sources": {}, "ignored": 0}
    for source, lines in split_sources(text).items():
        # Lines from Gatekeeper's whole log (Whisper's, and the state lines logged when it
        # starts): read on their own in build(), not the window's warnings and errors.
        if source in ("whisper", "startup"):
            continue
        groups: dict[tuple, dict] = {}
        for e in log_events(lines):
            if any(p.search(e["message"]) for p in NOISE):
                out["ignored"] += 1
                continue
            key = (
                e["level"],
                e["logger"],
                normalize(e["message"]),
                normalize(e["exception"] or ""),
            )
            if key in groups:
                groups[key]["count"] += 1
                groups[key]["last"] = e["time"] or groups[key]["last"]
            else:
                groups[key] = {
                    "level": e["level"],
                    "logger": e["logger"],
                    "message": e["message"][:300],
                    "exception": e["exception"],
                    "where": e["where"],
                    "count": 1,
                    "first": e["time"],
                    "last": e["time"],
                }
        kinds = sorted(groups.values(), key=lambda g: (-LEVELS[g["level"]], -g["count"]))
        out["sources"][source] = {
            "kinds": len(kinds),
            "errors": sum(g["count"] for g in kinds if g["level"] in ERROR_LEVELS),
            "warnings": sum(g["count"] for g in kinds if g["level"] == "WARNING"),
            "top": kinds[:MAX_LOG_KINDS],
        }
    return out


def whisper_info(lines: Iterable[str]) -> dict:
    """Whisper's model and device (from its last load), each transcription's time, and how
    many answers were ignored as made up from noise."""
    info: dict = {"model": None, "device": None, "compute_type": None, "fallback": False}
    turns = []
    split: dict[str, list[float]] = {"features": [], "model": [], "load": []}
    made_up = silent = 0
    slowest = 0.0  # the slowest transcription with its disk counts (Gatekeeper#142)
    for line in lines:
        if m := WHISPER_LOAD.search(line):
            info.update(m.groupdict(), fallback=False)
        elif WHISPER_FALLBACK in line:
            info["fallback"] = True
        elif m := TRANSCRIBED.search(line):
            turns.append((float(m["audio"]), float(m["seconds"])))
            if m["disk_waits"] is not None and float(m["seconds"]) >= slowest:
                slowest = float(m["seconds"])
                info["slowest_disk"] = {
                    "disk_waits": int(m["disk_waits"]),
                    "swap_ins": int(m["swap_ins"]),
                }
            if m["model"]:
                for key in split:
                    split[key].append(float(m[key]))
        elif MADE_UP in line:
            made_up += 1
        elif NOT_TRANSCRIBED in line:
            silent += 1
    info["made_up_ignored"] = made_up
    info["silent_turns_skipped"] = silent
    if info["fallback"]:
        info["device"] = "cpu"
    seconds = [s for _, s in turns]
    info["transcriptions"] = len(turns)
    if turns:
        info["median_seconds"] = round(percentile(seconds, 0.5), 2)
        info["p90_seconds"] = round(percentile(seconds, 0.9), 2)
        info["max_seconds"] = round(max(seconds), 2)
        info["median_audio_seconds"] = round(percentile([a for a, _ in turns], 0.5), 1)
    if split["model"]:
        # Where the time goes (Gatekeeper#16): reading the audio and its features, the
        # model itself, and how busy the host's CPUs were.
        info["median_features_seconds"] = round(percentile(split["features"], 0.5), 2)
        info["median_model_seconds"] = round(percentile(split["model"], 0.5), 2)
        info["median_load"] = round(percentile(split["load"], 0.5), 1)
    return info


def reply_info(visits: list[dict]) -> dict:
    """How listening ended, how soon replies started after the answer (the conversation
    engine's ``endpoint`` and ``reply_latency`` visit fields), and the tailored
    conversations held (``flow``: emergency, law_enforcement, civic)."""
    seconds = [v["reply_latency"] for v in visits if v.get("reply_latency") is not None]
    info: dict = {
        "count": len(seconds),
        "endpoints": dict(collections.Counter(v["endpoint"] for v in visits if v.get("endpoint"))),
        "conversations": dict(collections.Counter(v["flow"] for v in visits if v.get("flow"))),
    }
    if seconds:
        info["median_seconds"] = round(percentile(seconds, 0.5), 2)
        info["p90_seconds"] = round(percentile(seconds, 0.9), 2)
        info["max_seconds"] = round(max(seconds), 2)
    return info


def quick_reply_info(records: list[dict]) -> dict:
    """The resident's quick replies from the notification (``quick_reply`` records):
    which, what became of them (said, too_late, busy, failed), how long after the
    notification, and how many found nobody left on the porch."""
    details = [r.get("details") or {} for r in records]
    after = [d["after_seconds"] for d in details if d.get("after_seconds") is not None]
    info: dict = {
        "count": len(records),
        "replies": dict(collections.Counter(d.get("reply") for d in details)),
        "results": dict(collections.Counter(d.get("result") for d in details)),
        "nobody_there": sum(1 for d in details if d.get("present") is False),
    }
    if after:
        info["median_after_seconds"] = round(percentile(after, 0.5), 1)
    return info


def package_info(records: list[dict], lines: list[str]) -> dict:
    """Packages left and picked up (package_* records), and how the doorstep checks
    after visits went (packages.py's log lines), for tuning its thresholds."""
    outcomes = collections.Counter(r.get("outcome") for r in records)
    checked = changes = retries = 0
    not_checked: collections.Counter = collections.Counter()
    scores = []
    for line in lines:
        if m := DOORSTEP_CHECKED.search(line):
            checked += 1
            changes += int(m.group(1))
        elif DOORSTEP_RETRY.search(line):
            retries += 1  # the lighting changed: compared again a minute later
        elif m := DOORSTEP_NOT_CHECKED.search(line):
            reason = m.group(1)
            lighting = "changed" in reason or "lighting" in reason
            not_checked["lighting" if lighting else reason] += 1
        elif m := DOORSTEP_SCORE.search(line):
            scores.append((float(m.group(1)), float(m.group(2))))
    return {
        "delivered": outcomes.get("package_delivered", 0),
        "picked_up": outcomes.get("package_picked_up", 0),
        "checked": checked,
        "not_checked": dict(not_checked),  # visits whose doorstep wasn't compared
        "retries": retries,  # comparisons put off for the lighting
        "changes": changes,
        # The highest package scores of the day's changes: (after, before).
        "top_scores": sorted(scores, reverse=True)[:5],
    }


def frigate_info(stats: dict | None, camera: str) -> dict | None:
    if not stats:
        return None
    cam = stats.get("cameras", {}).get(camera, {})
    return {
        "detectors": {
            name: d.get("inference_speed") for name, d in stats.get("detectors", {}).items()
        },
        **{k: cam.get(k) for k in ("camera_fps", "process_fps", "detection_fps", "skipped_fps")},
    }


# The report ------------------------------------------------------------------------


@dataclass
class Inputs:
    now: float
    visits: list[dict]  # visit records that ended in the window
    window_visits: list[dict]  # ... plus the hour before, for the cooldown windows
    notifications: list[dict]  # notification attempts, from 10 min before the window
    tracked_since: float  # the first notification ever logged
    arrivals: list[dict] | None  # Frigate's person events in the trigger zones; None: no API
    stats: dict | None  # Frigate's /api/stats
    log_text: str
    host: dict
    camera: str = "front_door"
    cooldown: float = 90.0
    whisper_device: str = "auto"  # the WHISPER_DEVICE setting
    trigger_zones: tuple[str, ...] = ()  # the TRIGGER_ZONES setting
    # Gatekeeper's greetings and no-answer lines by phrase key (Settings.greeting_texts,
    # no_answer_texts), to name them.
    line_texts: dict[str, str] = field(default_factory=dict)
    # The knocks heard in the window (knock.py), or None when the listener is off.
    knocks: list[dict] | None = None
    knock_listener: str = "shadow"  # the KNOCK_LISTENER setting: "on" starts visits
    # Gatekeeper's delivery guesses (visitor_type.py) against the owner's labels.
    delivery_guess: dict | None = None
    # The conversation model in shadow (conversation_model_info), or None when it's off.
    conversation_model: dict | None = None
    # Visits the owner labelled in the window (Visits page): each record with its "label".
    labelled: list[dict] = field(default_factory=list)
    own_perception: str = "off"  # the OWN_PERCEPTION setting
    perception: str = "frigate"  # the PERCEPTION setting: what starts the visits
    # The host's memory and swap when the report ran (paging.memory), or None.
    memory: dict | None = None
    version: str = "?"
    hours: int = HOURS


def build(i: Inputs) -> dict:
    since = i.now - i.hours * 3600
    host = i.host
    # The household coming out of the front door, or back in soon after, isn't
    # greeted or notified (the door zone): counted on their own.
    left = [v for v in i.visits if v.get("outcome") == "left"]
    returned = [v for v in i.visits if v.get("outcome") == "returned"]
    stepped_out = [v for v in i.visits if v.get("outcome") == "stepped_out"]
    delivery_trips = [v for v in i.visits if v.get("outcome") == "delivery_trip"]
    entered = [v for v in i.visits if v.get("outcome") == "entered"]
    household = [v for v in i.visits if v.get("outcome") == "household"]
    visits = [v for v in i.visits if v.get("outcome") not in NOT_VISITS]
    quick = quick_reply_info([v for v in i.visits if v.get("outcome") == "quick_reply"])
    outcomes = collections.Counter(v.get("outcome") for v in visits)

    # Every visit notified, in time?
    ok = {n["event_id"]: n for n in i.notifications if n.get("ok")}
    tracked = [v for v in visits if v["ts"] >= i.tracked_since]
    unnotified = [v for v in tracked if v["event_id"] not in ok]
    slowest = max((n["seconds"] for n in ok.values()), default=0.0)

    logs = summarize_logs(i.log_text)
    sources = split_sources(i.log_text)
    # Every porch arrival greeted? The arrivals are what starts the visits: Frigate's
    # events, or own perception's tracks (PERCEPTION=own; Frigate's are then only
    # compared with them). One is covered if it started during a visit or its cooldown
    # (merged into it).
    own_visits = i.perception == "own"
    arrivals_since = since
    if own_visits:
        arrivals, arrivals_since = own_arrivals(
            sources.get("gatekeeper", []), list(i.trigger_zones), since
        )
    else:
        arrivals = i.arrivals or []
    windows = [(visit_start(v) - 5, v["ts"] + i.cooldown) for v in i.window_visits]
    missed = [e for e in arrivals if not any(a <= e["start_time"] <= b for a, b in windows)]
    whisper = whisper_info(sources.get("whisper", []) + sources.get("gatekeeper", []))
    frigate = frigate_info(i.stats, i.camera)
    deploys = host.get("deploys", [])
    # A recreated container (a deploy) starts a new log: what came before is gone, unless
    # deploy.sh kept it (kept_logs: the daily report prepended the replaced one's log).
    kept = set(host.get("kept_logs", []))
    recreated = {
        name: ts
        for name, iso in host.get("created", {}).items()
        if (ts := utc_timestamp(iso)) and ts > since
    }
    created = {name: ts for name, ts in recreated.items() if name not in kept}
    logs["since"] = {name: local(ts) for name, ts in created.items()}
    logs["kept"] = {name: local(ts) for name, ts in recreated.items() if name in kept}
    # Why each wasn't greeted. Gatekeeper merges someone into the person who just left by
    # the door, or who was just recognized, on purpose (one person's split track, or the
    # household together): listed apart, not a miss.
    why = missed_why(missed, sources.get("gatekeeper", []), created.get("gatekeeper"))
    kept_why = [not MERGED_ON_PURPOSE.search(w["gatekeeper"] or "") for w in why]
    merged = [w for w, k in zip(why, kept_why, strict=True) if not k]
    missed = [e for e, k in zip(missed, kept_why, strict=True) if k]
    why = [w for w, k in zip(why, kept_why, strict=True) if k]
    # A watchdog exit is what restarts the container: one hang, not two. A restart the
    # settings page asked for (#154) is on purpose: not a hang.
    settings_page = settings_page_info(sources.get("gatekeeper", []), recreated.get("gatekeeper"))
    restarts = max(0, host.get("restarts", 0) - settings_page.pop("current_restarts", 0))
    hangs = outcomes.get("timeout", 0) + max(host.get("hang_exits", 0), restarts)

    checks: list[dict] = []

    def check(name: str, passed: bool, problem: str) -> None:
        checks.append({"name": name, "ok": bool(passed), "problem": None if passed else problem})

    if i.arrivals is None and not own_visits:  # with PERCEPTION=own, Frigate is optional
        check("frigate_api", False, "Frigate's API didn't answer")
    else:
        check("arrivals_greeted", not missed, f"{len(missed)} porch arrival(s) not greeted")
    check("visits_notified", not unnotified, f"{len(unnotified)} visit(s) not notified")
    check("notify_speed", slowest <= NOTIFY_SECONDS, f"slowest notification {slowest:.1f} s")
    check("no_hangs", not hangs, f"{hangs} hang/restart(s)")
    check("no_visit_errors", not outcomes.get("error"), f"{outcomes.get('error')} visit error(s)")
    speaker_down = sum(outcomes.get(o, 0) for o in SPEAKER_DOWN)
    check(
        "talkback",
        not speaker_down,
        f"{speaker_down} visit(s) where the doorbell speaker didn't connect",
    )
    silent = host.get("silent_audio_hours", [])
    audio_check = audio_check_info(host.get("audio_check", []), since)
    # An alert means restarting Frigate didn't bring the audio back. A silent hour or two
    # that audio-check.sh fixed (every restart brought the audio back) is the designed
    # recovery, not a failure (#170): the Recording audio line still lists them.
    healed = (
        len(silent) <= HEALED_SILENT_HOURS
        and audio_check["restarted"]
        and audio_check["audio_back"] >= len(audio_check["restarted"])
    )
    check(
        "recording_audio",
        (not silent or healed) and not audio_check["alerted"],
        f"no recording audio in {len(silent)} hour(s)"
        if silent
        else "audio check alerted: restarting Frigate didn't bring the audio back",
    )
    check(
        "healthy", host.get("health", "healthy") == "healthy", f"Gatekeeper is {host.get('health')}"
    )
    gk_errors = logs["sources"].get("gatekeeper", {}).get("errors", 0)
    check("gatekeeper_log_errors", not gk_errors, f"{gk_errors} error(s) in Gatekeeper's log")
    frigate_errors = logs["sources"].get("frigate", {}).get("errors", 0)
    dropouts, outside = frigate_dropouts(sources.get("frigate", []))
    if "frigate" in logs["sources"]:
        logs["sources"]["frigate"]["dropouts"] = dropouts
    check(
        "frigate_log_errors",
        dropouts <= MAX_DROPOUTS and outside <= FRIGATE_ERRORS,
        f"{frigate_errors} error(s) in Frigate's log"
        + (f", {dropouts} camera dropouts" if dropouts > MAX_DROPOUTS else ""),
    )
    if frigate:
        fps = frigate["camera_fps"] or 0.0
        skipped = frigate["skipped_fps"] or 0.0
        check("camera_frames", fps >= MIN_CAMERA_FPS, f"camera at {fps:.1f} fps")
        check(
            "detection_keeps_up",
            skipped <= MAX_SKIPPED_SHARE * max(fps, 1.0),
            f"detection skips {skipped:.1f} of {fps:.1f} fps",
        )
        slow = {k: v for k, v in frigate["detectors"].items() if (v or 0) > DETECTOR_MS}
        check(
            "detector_speed",
            not slow,
            ", ".join(f"{k} detector at {v:.0f} ms" for k, v in slow.items()),
        )
    if whisper["device"]:
        on_cpu_by_mistake = whisper["fallback"] or (
            i.whisper_device == "cuda" and whisper["device"] != "cuda"
        )
        check("whisper_device", not on_cpu_by_mistake, "Whisper fell back to the CPU")
    if whisper["transcriptions"]:
        limit = TRANSCRIBE_P90_SECONDS["cuda" if whisper["device"] == "cuda" else "cpu"]
        check(
            "transcription_speed",
            whisper["p90_seconds"] <= limit,
            f"Whisper p90 {whisper['p90_seconds']:.1f} s per answer",
        )
    replies = reply_info(visits)
    replies["tap_down_turns"] = sum(TAP_DOWN in line for line in sources.get("gatekeeper", []))
    if replies["count"]:
        limit = REPLY_P90_SECONDS["cuda" if whisper["device"] == "cuda" else "cpu"]
        check(
            "reply_speed",
            replies["p90_seconds"] <= limit,
            f"replies p90 {replies['p90_seconds']:.1f} s after the answer",
        )
    if replies["endpoints"] or replies["tap_down_turns"]:
        lost, down = replies["endpoints"].get("tap_lost", 0), replies["tap_down_turns"]
        problems = [f"the audio tap was lost during {lost} visit(s)"] if lost else []
        if down:
            problems.append(f"the audio tap was down for {down} listening turn(s)")
        check("audio_tap", not problems, "; ".join(problems))
    if quick["count"]:
        failed = quick["results"].get("failed", 0)
        check("quick_replies", not failed, f"{failed} quick reply(ies) couldn't be said")
    # Own perception against Frigate's arrivals (when there's a Frigate to compare with).
    # The state lines logged when Gatekeeper started: with no restart in the window, the
    # last one before it says how the day began (Gatekeeper#166).
    startup = sources.get("startup", [])
    own_on = last_before(startup, since, OWN_ON)
    own = own_perception_info(
        i.arrivals or [],
        sources.get("gatekeeper", []),
        list(i.trigger_zones),
        i.now,
        since,
        visits_since=arrivals_since if own_visits else None,
        visits=i.visits,
        mode=OWN_ON.match(GATEKEEPER_LINE.match(own_on[0])["message"])["mode"]
        if own_on
        else "shadow",
    )
    doorbell = doorbell_info(button_before(startup, since) + sources.get("gatekeeper", []))
    if doorbell:
        stopped = doorbell["stops"][-1]["at"] if doorbell["stops"] else "?"
        check(
            "doorbell_button",
            doorbell["listening"],
            f"the doorbell button isn't heard: its listener stopped at {stopped}",
        )
    if own and own["missed_visits"]:
        # Starting the visits, its misses are porch arrivals nobody greeted, which the
        # arrivals_greeted check can't see (it counts own perception's own tracks).
        check(
            "own_perception",
            False,
            f"own perception starts the visits but missed {own['missed_visits']} of Frigate's "
            "porch arrivals: not greeted",
        )
    elif i.own_perception != "off":
        check("own_perception", own is not None, "own perception is on but logged nothing")
    if own and own_visits:
        # Starting the visits on a dark camera: arrivals can't be missed, so arrivals_greeted
        # and own_perception stay green while nothing at the door is seen.
        blind, outages = own["blind"], own.get("outages") or []
        check(
            "camera_watched",
            not blind and not outages,
            f"the camera was blind for {len(blind)} hour(s) (to {', '.join(blind[:6])}"
            f"{', …' if len(blind) > 6 else ''}): nobody at the door could be seen"
            if blind
            else f"the camera's stream was down for {outages_text(outages)}: nobody at the "
            "door could be seen",
        )
    recording = recording_info(sources.get("gatekeeper", []))
    if recording:
        check("recording", not recording["failed"], f"{recording['failed']} recording(s) failed")
    wrong_passwords = wrong_password_info(sources.get("gatekeeper", []))
    hub_name = hub_name_info(sources.get("gatekeeper", []), i.now)
    if hub_name:
        days = hub_name["days_left"]
        check(
            "hub_name",
            not hub_name["gave_up"] and days is not None and days >= HUB_NAME_MIN_DAYS,
            "the hub name gave up (its claim code or name refused)"
            if hub_name["gave_up"]
            else "the hub name has no certificate"
            if days is None
            else f"the hub name's certificate runs out in {days} day(s)",
        )
    failed_deploys = [d for d in deploys if d.get("result") not in ("deployed", "moved")]
    check("deploys", not failed_deploys, f"{len(failed_deploys)} failed deploy(s)")

    return {
        "schema": SCHEMA,
        "generated": datetime.datetime.fromtimestamp(i.now).isoformat(timespec="seconds"),
        "hours": i.hours,
        "window": [local(since), local(i.now)],
        "gatekeeper": {
            "version": i.version,
            "commit": host.get("commit"),
            "subject": host.get("subject"),
            "image": host.get("image"),
            "health": host.get("health"),
            "up_since_utc": host.get("started"),
        },
        "host_memory": i.memory,
        "web_app": {
            "opened": sum(OPENED_FROM_APP in line for line in sources.get("gatekeeper", [])),
            **({"live": live} if (live := live_info(sources.get("gatekeeper", []))) else {}),
            **({"settings_page": settings_page} if settings_page else {}),
        },
        "checks": checks,
        "visits": [
            {"start": local(visit_start(v)), **{k: val for k, val in v.items() if k != "ts"}}
            for v in i.visits
        ],
        "counts": {
            "visits": len(visits),
            "left_by_door": len(left),
            "returned": len(returned),
            "stepped_out": len(stepped_out),
            "delivery_trips": len(delivery_trips),
            "went_inside": len(entered),
            "recognized": recognized_info(household, sources.get("gatekeeper", [])),
            "return_gaps": return_gaps(i.visits),
            "labels": label_info(i.labelled),
            "labels_face_disputed": label_face_disputes(i.labelled),
            "greeting_lines": line_info(i.visits, "greeting"),
            "no_answer_lines": line_info(i.visits, "no_answer"),
            "walked_away": sum(1 for v in visits if (v.get("details") or {}).get("walked_away")),
            "triggers": dict(collections.Counter(v.get("trigger", "person") for v in visits)),
            "classifications": dict(collections.Counter(classification(v) for v in visits)),
            "outcomes": dict(outcomes),
        },
        "arrivals": {
            "total": len(arrivals) if i.arrivals is not None or own_visits else None,
            "by": "own perception" if own_visits else "Frigate",
            "since": local(arrivals_since) if arrivals_since > since else None,
            "missed": [local(e["start_time"]) for e in missed],
            "why": why,
            "merged": merged,
        },
        "notifications": {
            "tracked": len(tracked),
            "notified": len(tracked) - len(unnotified),
            "unnotified": [v["event_id"] for v in unnotified],
            "slowest_seconds": round(slowest, 2),
            "failed_attempts": sum(1 for n in i.notifications if not n.get("ok")),
            "backends": notify_backends(i.notifications, {v["event_id"] for v in tracked}),
        },
        "hangs": {
            "timeouts": outcomes.get("timeout", 0),
            "watchdog_exits": host.get("hang_exits", 0),
            "restarts": host.get("restarts", 0),
            "settings_page_restarts": settings_page.get("restarts", 0),
        },
        "recording_audio": {"silent_hours": silent, "audio_check": audio_check},
        "whisper": whisper,
        "replies": replies,
        "quick_replies": quick,
        "packages": package_info(
            [v for v in i.visits if str(v.get("outcome", "")).startswith("package_")],
            sources.get("gatekeeper", []),
        ),
        "frigate": frigate,
        "own_perception": own,
        "recording": recording,
        "hub_name": hub_name,
        "relay": relay_info(
            sources.get("gatekeeper", []),
            last_before(startup, since, RELAY_UP, RELAY_OFF, RELAY_CONNECT_FAILED, RELAY_CLOSED)
            + last_before(startup, since, RELAY_ROUTE),
        ),
        "wrong_passwords": wrong_passwords,
        "delivery_guess": i.delivery_guess,
        "conversation_model": i.conversation_model,
        "threats": threat_info(visits),
        "knocks": None
        if i.knocks is None
        else {
            "heard": len(i.knocks),
            "nobody_on_camera": sum(1 for k in i.knocks if not k.get("on_camera")),
            "during_visit": sum(1 for k in i.knocks if k.get("in_visit")),
            "at": [local(k["at"]) for k in i.knocks],
            # Each knock's score and where it was heard, for tuning KNOCK_THRESHOLD (#169).
            "list": [
                {
                    "at": local(k["at"]),
                    "score": k.get("score"),
                    "on_camera": bool(k.get("on_camera")),
                    "in_visit": bool(k.get("in_visit")),
                }
                for k in i.knocks
            ],
            "listener": i.knock_listener,
            **knock_stats(sources.get("gatekeeper", []), since),
        },
        "line_texts": i.line_texts,
        "doorbell": doorbell,
        "deploys": deploys,
        "logs": logs,
    }


# Rendering -------------------------------------------------------------------------


def problems(report: dict) -> list[str]:
    return [c["problem"] for c in report["checks"] if not c["ok"]]


def title(report: dict) -> str:
    found = problems(report)
    return "Gatekeeper daily report: " + ("; ".join(found) if found else "all clear")


def summary_lines(report: dict) -> list[str]:
    counts, n = report["counts"], report["notifications"]
    gk, w, f = report["gatekeeper"], report["whisper"], report["frigate"]
    labels = (
        ", ".join(
            f"{k} {v}" for k, v in sorted(counts["classifications"].items(), key=lambda kv: -kv[1])
        )
        or "none"
    )
    triggers = counts["triggers"]
    household = [
        f"{n} {what}"
        for n, what in (
            (counts.get("left_by_door"), "came out of the door and left"),
            (counts.get("stepped_out"), "came out and went back in"),
            (counts.get("returned"), "came back soon after"),
            (counts.get("delivery_trips"), "more trip(s) of a delivery"),
            (
                len(report["arrivals"].get("merged") or []),
                "taken for someone who had just left or was just recognized",
            ),
        )
        if n
    ]
    lines = [
        f"Last {report['hours']} h, to {report['window'][1]}",
        f"Visits: {counts['visits']} (person {triggers.get('person', 0)}, "
        f"button {triggers.get('button', 0)}"
        + (f", knock {triggers['knock']}" if triggers.get("knock") else "")
        + f"): {labels}",
        "Porch arrivals"
        + (" (own perception)" if report["arrivals"].get("by") == "own perception" else "")
        + (f" since {report['arrivals']['since']}" if report["arrivals"].get("since") else "")
        + f": {report['arrivals']['total']}, "
        f"not greeted {len(report['arrivals']['missed'])}"
        + (f"; {', '.join(household)} (not greeted, on purpose)" if household else ""),
        f"Notified: {n['notified']}/{n['tracked']}, slowest {n['slowest_seconds']:.2f} s"
        + (
            " ("
            + ", ".join(
                f"{name} {b['sent']}" + (f", {b['failed']} failed" if b["failed"] else "")
                for name, b in n["backends"].items()
            )
            + ")"
            if n.get("backends")
            else ""
        ),
    ]
    rec = counts.get("recognized") or {}
    if rec.get("count") or rec.get("watches"):
        names = ", ".join(f"{n} {k}" for n, k in rec.get("names", {}).items())
        lines.append(
            f"Recognized by face: {rec.get('count', 0)} (not greeted {rec.get('not_greeted', 0)}, "
            f"stopped during the visit {rec.get('stopped', 0)})"
            + (f": {names}" if names else "")
            + f"; faces seen on {rec.get('with_faces', 0)} of {rec.get('watches', 0)} "
            "times someone was on camera"
            + (
                "; matched in watches: " + ", ".join(f"{n} {k}" for n, k in rec["matched"].items())
                if rec.get("matched")
                else ""
            )
            + (
                "; recognized with no household record (after the greeting, or they "
                "answered): " + ", ".join(f"{n} {k}" for n, k in rec["no_record"].items())
                if rec.get("no_record")
                else ""
            )
        )
    if page := rec.get("faces_page"):
        done = []
        if page.get("enrolled"):
            done.append("enrolled " + ", ".join(f"{n} {k}" for n, k in page["enrolled"].items()))
        if page.get("deleted"):
            done.append(f"deleted {page['deleted']} kept face(s)")
        if page.get("forgot"):
            done.append("forgot " + ", ".join(page["forgot"]))
        if page.get("purged"):
            done.append(f"purged every face ({page['purged']}x)")
        if page.get("captures"):
            done.append(f"captured at the door {page['captures']} time(s)")
        lines.append("Faces page: " + "; ".join(done))
    if counts.get("walked_away"):
        lines.append(
            f"Walked away after the greeting: {counts['walked_away']} (a send-off, not the "
            "no-answer line)"
        )
    texts = report.get("line_texts") or {}
    for kind, name in (("greeting_lines", "Greetings"), ("no_answer_lines", "No-answer lines")):
        if said_lines := counts.get(kind):
            said = sum(x["said"] for x in said_lines.values())
            answered = sum(x["answered"] for x in said_lines.values())
            best = sorted(said_lines.items(), key=lambda kv: (-kv[1]["answered"], -kv[1]["said"]))
            lines.append(
                f"{name}: said {said} time(s), answered {answered}"
                + (
                    "; answered after "
                    + "; ".join(
                        f"{k} {x['answered']}/{x['said']} ({texts.get(k, '')[:40]}...)"
                        for k, x in best[:5]
                        if x["answered"]
                    )
                    if answered
                    else ""
                )
            )
    if rec := report.get("recording"):
        lines.append(
            f"Recording: {rec['clips']} clip(s), {rec['minutes']:g} min, {rec['mb']} MB, "
            f"{rec['people']} person(s) pictured"
            + (f"; {rec['failed']} failed" if rec["failed"] else "")
        )
    if hub := report.get("hub_name"):
        staging = ", Let's Encrypt staging" if hub["staging"] else ""
        state = (
            f"{hub['name']} → {hub['address']}, certificate until {hub['until']} "
            f"({hub['days_left']} days{staging})"
            if hub["name"]
            else "no certificate yet"
        )
        extra = [
            f"{hub['new_certificates']} new certificate(s)" if hub["new_certificates"] else "",
            f"{hub['failures']} failed try(ies)" if hub["failures"] else "",
            "gave up" if hub["gave_up"] else "",
            "the home network's DNS drops the name" if hub["dns_drops_it"] else "",
        ]
        lines.append(f"Hub name: {state}" + "".join(f"; {x}" for x in extra if x))
    if relay := report.get("relay"):
        lines.append(relay_text(relay))
    if wrong := report.get("wrong_passwords"):
        sources = ", ".join(f"{a} ×{n}" for a, n in sorted(wrong["addresses"].items()))
        lines.append(f"Wrong passwords on the web page: {wrong['count']} (from {sources})")
    if (th := report.get("threats")) and th["visits"]:
        levels = ", ".join(
            f"{LEVEL_NAMES[int(level)]} {n}" for level, n in sorted(th["levels"].items())
        )
        signs = ", ".join(f"{s} {n}" for s, n in sorted(th["signs"].items(), key=lambda kv: -kv[1]))
        lines.append(
            f"Threat signs: {th['visits']} visit(s), {levels} ({th['acted']} acted on); "
            f"{signs}: {', '.join(th['at'][:10])}"
        )
    if (kn := report.get("knocks")) is not None:
        lines.append(
            "Knocks heard "
            + ("(a knock starts a visit)" if kn.get("listener") == "on" else "(shadow)")
            + f": {kn['heard']}"
            + (
                f" ({kn['nobody_on_camera']} with nobody on camera, {kn['during_visit']} during "
                f"a visit): {', '.join(knock_text(k) for k in kn['list'][:10])}"
                if kn["heard"]
                else ""
            )
            + (
                f"; {kn['checks']} sound(s) checked"
                + (f" to {kn['checked_to']}" if kn.get("checked_to") else "")
                + f", top score {kn['top_score']:.2f}"
                + (f" in the hour to {kn['top_at']}" if kn.get("top_at") else "")
                + (
                    ", which began before this report's window"
                    if kn.get("top_before_window")
                    else ""
                )
                if kn["stats_hours"]
                else "; no checks logged"
            )
        )
    if dg := report.get("delivery_guess"):
        d, o = dg["deliveries"], dg["others"]
        lines.append(
            f"Delivery guess (shadow): {dg['guessed']} visit(s) guessed, "
            f"{dg['deliveries_guessed']} as deliveries"
            # Which visits (Gatekeeper#256); reports from before it have no list.
            + (
                " ("
                + ", ".join(
                    f"{v['at']} {'package seen' if v['package'] else 'no package seen'}"
                    for v in dg["delivery_visits"]
                )
                + ")"
                if dg.get("delivery_visits")
                else ""
            )
            + "; against your labels so far, "
            f"deliveries {d['right']} of {d['of']} "
            f"right, others {o['right']} of {o['of']}"
        )
    if (cm := report.get("conversation_model")) is not None:
        lines.append(conversation_model_line(cm))
    if counts.get("labels"):
        from gatekeeper.visits import LABEL_NAMES

        lines.append(
            "Your labels (Visits page): "
            + "; ".join(
                f"{LABEL_NAMES.get(label, label)} {sum(calls.values())} (Gatekeeper: "
                + ", ".join(f"{c} {n}" for c, n in calls.items())
                + ")"
                for label, calls in counts["labels"].items()
            )
        )
    if counts.get("labels_face_disputed"):
        from gatekeeper.visits import LABEL_NAMES

        lines.append(
            "Labelled otherwise after a face recognition (a false face match? check the "
            "snapshot): "
            + "; ".join(
                f"{d['at']} {d['name'] or '?'} → {LABEL_NAMES.get(d['label'], d['label'])}"
                for d in counts["labels_face_disputed"]
            )
        )
    if counts.get("went_inside"):
        lines.append(
            f"Went inside without answering: {counts['went_inside']} "
            "(greeted, then stopped; quiet notification)"
        )
    # Each arrival not greeted, right under the arrivals.
    lines[3:3] = [
        f"Not greeted at {m['start']}: Frigate saw them "
        + (f"{m['seconds']:g} s" if m["seconds"] is not None else "(still going)")
        + f"; Gatekeeper: {m['gatekeeper'] or 'nothing logged'}"
        for m in report["arrivals"].get("why", [])
    ] + [
        f"Not greeted on purpose at {m['start']}: Gatekeeper {m['gatekeeper']}"
        for m in report["arrivals"].get("merged") or []
    ]
    if counts.get("return_gaps"):
        lines.append(
            "Next arrival after someone left by the door: "
            + ", ".join(
                f"{g['seconds']} s ({'greeted' if g['greeted'] else 'not greeted'})"
                for g in counts["return_gaps"]
            )
        )
    made_up = (
        f", {w['made_up_ignored']} made-up answer(s) ignored" if w.get("made_up_ignored") else ""
    ) + (
        f", {w['silent_turns_skipped']} silent turn(s) not transcribed"
        if w.get("silent_turns_skipped")
        else ""
    )
    if w["transcriptions"]:
        lines.append(
            f"Whisper: {w['model']} on {w['device']}, {w['transcriptions']} answers, "
            f"median {w['median_seconds']:.1f} s (p90 {w['p90_seconds']:.1f} s"
            + (
                f"; model {w['median_model_seconds']:.1f} s, features "
                f"{w['median_features_seconds']:.1f} s, CPU load {w['median_load']:.1f}"
                if "median_model_seconds" in w
                else ""
            )
            + (f"; the slowest {paging.describe(d)}" if (d := w.get("slowest_disk")) else "")
            + f"){made_up}"
        )
    elif w["model"]:
        lines.append(f"Whisper: {w['model']} on {w['device']}, no answers{made_up}")
    r = report.get("replies") or {"count": 0, "endpoints": {}}
    if r.get("conversations"):
        lines.append(
            "Conversations: " + ", ".join(f"{k} {v}" for k, v in r["conversations"].items())
        )
    pk = report.get("packages") or {}
    if pk.get("checked") or pk.get("not_checked") or pk.get("delivered") or pk.get("picked_up"):
        not_checked = sum(pk["not_checked"].values())
        top = pk["top_scores"][0][0] if pk["top_scores"] else None
        lines.append(
            f"Packages: {pk['delivered']} delivered, {pk['picked_up']} picked up; doorstep "
            f"checked {pk['checked']} time(s)"
            + (f" ({not_checked} more not: {', '.join(pk['not_checked'])})" if not_checked else "")
            + (f", {pk['retries']} retried for the lighting" if pk.get("retries") else "")
            + f", {pk['changes']} change(s)"
            + (f", highest package score {top:.2f}" if top is not None else "")
        )
    q = report.get("quick_replies") or {"count": 0}
    if q["count"]:
        lines.append(
            f"Quick replies: {q['count']} ("
            + ", ".join(f"{k} {v}" for k, v in q["replies"].items())
            + "; "
            + ", ".join(f"{k} {v}" for k, v in q["results"].items())
            + ")"
            + (
                f", {q['median_after_seconds']:.0f} s after the notification (median)"
                if "median_after_seconds" in q
                else ""
            )
            + (f", {q['nobody_there']} with nobody there" if q["nobody_there"] else "")
        )
    if r["count"]:
        lines.append(
            f"Replies: {r['count']}, median {r['median_seconds']:.1f} s after the answer "
            f"(p90 {r['p90_seconds']:.1f} s; the camera adds ~2.4 s)"
        )
    if r["endpoints"]:
        lines.append(
            "Listening ended: "
            + ", ".join(f"{k} {v}" for k, v in r["endpoints"].items())
            + (
                f" (audio tap down for {r['tap_down_turns']} turn(s))"
                if r["tap_down_turns"]
                else ""
            )
        )
    if bell := report.get("doorbell"):
        stops = [
            f"{x['at']}"
            + (
                f", back after {x['back_minutes']:g} min"
                if x["back_minutes"] is not None
                else ", not back"
            )
            for x in bell["stops"]
        ]
        parts = []
        if bell["firmware"]:
            parts.append(
                "firmware "
                + " → ".join(bell["firmware"])
                + (" (updated)" if len(bell["firmware"]) > 1 else "")
            )
        if stops:
            parts.append(f"button listener stopped: {'; '.join(stops)}")
        lines.append("Doorbell: " + "; ".join(parts))
    if own := report.get("own_perception"):
        starts = own.get("mode") == "visits"
        lines.append(
            f"Own perception ({'starts the visits' if starts else 'shadow'}, since "
            f"{own['since']}): saw {own['seen']} of {own['arrivals']} of Frigate's porch "
            "arrivals in the zone"
            + (f", {elsewhere_text(own)}" if own["seen_elsewhere"] else "")
            + (f", missed {missed_near_text(own)}" if own["missed"] else "")
            + (
                f", {len(own['restarting'])} while Gatekeeper restarted"
                f" ({', '.join(own['restarting'])})"
                if own.get("restarting")
                else ""
            )
            + f"; {own['tracks']} track(s), {len(own['extra'])} on the porch Frigate didn't have"
            + (f" ({extra_tracks_text(own)})" if own["extra"] else "")
            + (
                f"; detector on {own['detected']} of {own['frames']} frames: "
                + "; ".join(
                    f"on {d['device']} {d['fps']} fps"
                    + (f", median {d['detector_ms']} ms" if d["detector_ms"] is not None else "")
                    + f" ({d['hours']:g} h)"
                    for d in own["devices"]
                )
                if own.get("devices")
                else ""
            )
            + (
                f"; blind {len(own['blind'])} h (under {MIN_CAMERA_FPS:g} fps)"
                if own.get("blind")
                else ""
            )
            + (f"; stream down {outages_text(own['outages'])}" if own.get("outages") else "")
        )
    if f:
        detectors = ", ".join(f"{k} {v:.0f} ms" for k, v in f["detectors"].items() if v)
        lines.append(f"Frigate: {detectors or 'no detector'}, camera {f['camera_fps']} fps")
    for source, s in report["logs"]["sources"].items():
        if s["errors"]:
            first = next(g for g in s["top"] if g["level"] in ERROR_LEVELS)
            lines.append(
                f"{source} log: {s['errors']} error(s)"
                + (f" ({s['dropouts']} camera dropout(s))" if s.get("dropouts") else "")
                + ", e.g. "
                f"{(first['exception'] or first['message'])[:80]}"
            )
    if since := report["logs"].get("since"):
        lines.append(
            "Logs only since the container was recreated: "
            + ", ".join(f"{name} from {t}" for name, t in since.items())
            + " (errors and Whisper's times before then aren't counted)"
        )
    if kept := report["logs"].get("kept"):
        lines.append(
            "Logs kept across the deploy: "
            + ", ".join(f"{name} (recreated {t})" for name, t in kept.items())
        )
    if report["deploys"]:
        lines.append(
            "Deploys: "
            + ", ".join(deploy_text(d) for d in report["deploys"])
        )
    silent = report["recording_audio"]["silent_hours"]
    audio = "OK" if not silent else "missing at " + ", ".join(silent)
    if ac := report["recording_audio"].get("audio_check"):
        done = [
            f"restarted Frigate at {', '.join(ac['restarted'])} (audio back {ac['audio_back']})"
            if ac["restarted"]
            else "",
            f"alerted at {', '.join(ac['alerted'])}" if ac["alerted"] else "",
            f"lock busy {ac['lock_busy']} time(s)" if ac["lock_busy"] else "",
        ]
        if done := [d for d in done if d]:
            audio += "; audio check " + ", ".join(done)
    lines.append("Recording audio: " + audio)
    if opened := (report.get("web_app") or {}).get("opened"):
        lines.append(f"Web app: opened from the home screen {opened} time(s)")
    if live := (report.get("web_app") or {}).get("live"):
        text = f"Live: started {live['started']} time(s)"
        if live["hd"]:
            text += f" (HD {live['hd']})"
        if live["started"]:
            text += (
                f", go2rtc answered in {live['answer_median']:.1f} s median, "
                f"{live['answer_max']:.1f} s max"
            )
        if live["failed"]:
            text += f"; {live['failed']} failed (go2rtc didn't answer)"
        lines.append(text)
    if page := (report.get("web_app") or {}).get("settings_page"):
        done = []
        if page["saved"]:
            changed = f" ({', '.join(page['changed'])})" if page["changed"] else ""
            done.append(f"saved {page['saved']} time(s){changed}")
        if page["forgotten"]:
            done.append(f"forgotten {page['forgotten']} time(s)")
        if page["restarts"]:
            done.append(f"restarted Gatekeeper {page['restarts']} time(s) (on purpose)")
        if page["in_use"]:
            done.append("in use at the last start: " + ", ".join(page["in_use"]))
        lines.append("Settings page: " + "; ".join(done))
    if mem := report.get("host_memory"):
        # A host short of memory swaps out what idles between visits (Gatekeeper#142).
        lines.append(
            f"Host memory, when the report ran: {mem['available'] / 1024:.1f} of "
            f"{mem['total'] / 1024:.1f} GB available; swap {mem['swap_used'] / 1024:.1f} of "
            f"{mem['swap_total'] / 1024:.1f} GB in use"
        )
    lines.append(
        f"Gatekeeper {gk['version']} ({(gk['commit'] or '?')[:7]}), "
        f"{gk['health']}, up since {gk['up_since_utc']} UTC"
    )
    return lines


def conversation_model_line(cm: dict) -> str:
    """The conversation model's day (conversation_model_info), in one line."""
    if not cm["visits"]:
        return "Conversation model (shadow): no visits answered"
    # JSON keys are strings once the report is saved and read back.
    warns = sorted((int(level), n) for level, n in cm["would_warn"].items())
    warned = sum(n for _, n in warns)
    parts = [
        f"{cm['visits']} visit(s), {cm['turns']} turn(s)",
        f"its kind of visit agrees with Gatekeeper's {cm['agrees']['right']} of "
        f"{cm['agrees']['of']}, with your labels {cm['labels_agree']['right']} of "
        f"{cm['labels_agree']['of']}",
        f"would have warned {warned}"
        + (
            " (threat level: " + ", ".join(f"{LEVEL_NAMES[level]} {n}" for level, n in warns) + ")"
            if warned
            else ""
        )
        # Which visits (Gatekeeper#195); reports from before it have no ``warned``.
        + (": " + ", ".join(cm["warned"]) if cm.get("warned") else ""),
    ]
    if cm["suspicious_not_warned"]:
        parts.append(f"{cm['suspicious_not_warned']} suspicious visit(s) it wouldn't have warned")
    broken = sum(cm["broken"].values())
    parts.append(
        f"{broken} line(s) break a house rule"
        + (f" ({', '.join(f'{r} {n}' for r, n in sorted(cm['broken'].items()))})" if broken else "")
    )
    if cm["unusable"]:
        parts.append(f"{cm['unusable']} answer(s) unusable")
    camera = cm.get("camera") or {}  # reports from before it had none
    if camera.get("described") or camera.get("not"):
        parts.append(
            f"described the picture of {camera['described']}"
            + (f" (couldn't for {camera['not']})" if camera["not"] else "")
        )
    if cm["errors"]:
        parts.append(f"{cm['errors']} visit(s) not answered (its server was down)")
    if cm["median_seconds"] is not None:
        parts.append(
            f"{cm['median_seconds']:.1f} s median, {cm['max_seconds']:.1f} s max"
            + (f" (the slowest {paging.describe(d)})" if (d := cm.get("slowest_disk")) else "")
        )
    waited = cm.get("waited") or {}  # reports from before it had none
    if waited.get("turns"):
        parts.append(
            f"{waited['turns']} turn(s) waited for its server (up to {waited['max_seconds']:.0f} s,"
            " not in the times)"
        )
    return f"Conversation model (shadow, {', '.join(cm['models']) or '?'}): " + "; ".join(parts)


def render_text(report: dict) -> str:
    return "\n".join([title(report), *summary_lines(report)])


def _cell(text) -> str:
    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def render_markdown(report: dict) -> str:
    out = [
        f"# {title(report)}",
        "",
        *[f"- {line}" for line in summary_lines(report)],
        "",
        "## Checks",
        "",
        "| Check | Result |",
        "|---|---|",
    ]
    out += [
        f"| {c['name']} | {'ok' if c['ok'] else '**' + _cell(c['problem']) + '**'} |"
        for c in report["checks"]
    ]
    out += ["", "## Visits", ""]
    if report["visits"]:
        out += [
            "| Start | Trigger | Outcome | Classification | Heard | Reply | Ended | Reply after |",
            "|---|---|---|---|---|---|---|---|",
        ]
        out += [
            f"| {v['start']} | {_cell(v.get('trigger'))} | {_cell(v.get('outcome'))} | "
            f"{_cell(v.get('classification'))} | {_cell(v.get('transcript'))} | "
            f"{_cell(v.get('response'))} | {_cell(v.get('endpoint'))} | "
            f"{_cell(v.get('reply_latency'))} |"
            for v in report["visits"]
        ]
    else:
        out.append("None.")
    out += ["", "## Logs", ""]
    for source, s in report["logs"]["sources"].items():
        out.append(f"### {source}: {s['errors']} error(s), {s['warnings']} warning(s)")
        out.append("")
        for g in s["top"]:
            line = f"- **{g['level']}** ×{g['count']} `{g['logger']}`: {g['message']}"
            if g["exception"]:
                line += f" → `{g['exception']}` {g['where']}"
            elif g["where"]:
                line += f" → {g['where']}"
            out.append(line + f" ({g['first']} – {g['last']})")
        out.append("")
    out.append(f"Known harmless lines ignored: {report['logs']['ignored']}.")
    return "\n".join(out) + "\n"


# Collecting on the rig -------------------------------------------------------------


def read_log(path: Path, after: float) -> list[dict]:
    """Records from a JSONL log and its rotated files (events.jsonl, events-*.jsonl)."""
    rows = []
    for name in sorted(glob.glob(str(path.with_name(f"{path.stem}*{path.suffix}")))):
        with open(name, encoding="utf-8") as f:
            rows += [r for r in map(json.loads, f) if r.get("ts", 0) >= after]
    return rows


def fetch_json(url: str) -> dict | list | None:
    try:
        with urllib.request.urlopen(url, timeout=10) as resp:
            return json.load(resp)
    except OSError:
        return None


def collect(
    settings,
    host: dict,
    log_text: str,
    now: float,
    hours: int = HOURS,
    fetch: Callable[[str], dict | list | None] = fetch_json,
) -> Inputs:
    from gatekeeper import __version__

    since = now - hours * 3600
    query = f"cameras={settings.camera_name}&labels=person&after={since:.0f}&limit=500"
    if settings.trigger_zone_list:
        query += "&zones=" + ",".join(settings.trigger_zone_list)
    visits = read_log(settings.event_log_file, since)
    return Inputs(
        now=now,
        visits=visits,
        window_visits=read_log(settings.event_log_file, since - 3600),
        notifications=read_log(settings.notification_log_file, since - 600),
        tracked_since=min(
            (n["ts"] for n in read_log(settings.notification_log_file, 0)), default=now
        ),
        arrivals=fetch(f"{settings.frigate_api}/api/events?{query}"),
        stats=fetch(f"{settings.frigate_api}/api/stats"),
        log_text=log_text,
        host=host,
        memory=paging.memory(),
        camera=settings.camera_name,
        cooldown=settings.cooldown_seconds,
        whisper_device=settings.whisper_device,
        trigger_zones=tuple(settings.trigger_zone_list),
        labelled=labelled_visits(settings, since),
        delivery_guess=delivery_guesses(settings, since),
        conversation_model=conversation_model_answers(settings, visits),
        knocks=knocks_heard(settings, since),
        knock_listener=settings.knock_listener,
        line_texts={**settings.greeting_texts(), **settings.no_answer_texts()},
        own_perception=settings.own_perception,
        perception=settings.perception,
        version=__version__,
        hours=hours,
    )


def knocks_heard(settings, since: float) -> list[dict] | None:
    if settings.knock_listener == "off":
        return None
    from gatekeeper.knock import Knocks

    return Knocks(settings.knocks_file).since(since)


def delivery_guesses(settings, since: float) -> dict | None:
    from gatekeeper.visitor_type import Guesses
    from gatekeeper.visits import Labels

    return delivery_guess_info(
        Guesses(settings.visit_guesses_file).all(), Labels(settings.visit_labels_file).all(), since
    )


def conversation_model_answers(settings, visits: list[dict]) -> dict | None:
    if settings.conversation_model == "off":
        return None
    from gatekeeper.conversation_model import Answers
    from gatekeeper.visits import Labels

    return conversation_model_info(
        Answers(settings.conversation_model_file).all(),
        visits,
        Labels(settings.visit_labels_file).all(),
    )


def labelled_visits(settings, since: float) -> list[dict]:
    """The visits the owner labelled since ``since`` (labels can come days after)."""
    from gatekeeper.visits import Labels

    new = {
        eid: x
        for eid, x in Labels(settings.visit_labels_file).all().items()
        if x.get("at", 0) >= since
    }
    if not new:
        return []
    records = {r.get("event_id"): r for r in read_log(settings.event_log_file, since - 30 * 86400)}
    return [{**records.get(eid, {"event_id": eid}), "label": x["label"]} for eid, x in new.items()]


def send(report: dict, settings) -> None:
    from gatekeeper.app import build_notify_backends
    from gatekeeper.notify import Notification

    found = problems(report)
    notification = Notification(
        title=title(report),
        message="\n".join(summary_lines(report)),
        tags=["warning"] if found else ["white_check_mark"],
        priority=4 if found else 2,
    )
    for backend in build_notify_backends(settings):
        backend.send(notification, None)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m gatekeeper.report",
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--logs",
        help="the containers' logs ('-' for stdin), in sections that start with '### <container>'",
    )
    parser.add_argument("--hours", type=int, default=HOURS)
    parser.add_argument(
        "--notify", action="store_true", help="also send the summary via the configured notifiers"
    )
    parser.add_argument(
        "--render",
        choices=["text", "markdown"],
        help="read a report (JSON) on stdin and print it as text or Markdown",
    )
    args = parser.parse_args(argv)

    if args.render:
        report = json.load(sys.stdin)
        sys.stdout.write(
            (render_text(report) + "\n") if args.render == "text" else render_markdown(report)
        )
        return 0

    from gatekeeper.config import Settings

    settings = Settings()
    log_text = ""
    if args.logs == "-":
        log_text = sys.stdin.read()
    elif args.logs:
        log_text = Path(args.logs).read_text(encoding="utf-8", errors="replace")
    host = json.loads(os.environ.get("REPORT_HOST") or "{}")
    report = build(collect(settings, host, log_text, time.time(), args.hours))
    json.dump(report, sys.stdout, indent=1, ensure_ascii=False)
    sys.stdout.write("\n")
    if args.notify:
        send(report, settings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
