"""Telling the resident who is at the door.

The Notifier runs as an ``Interaction.on_notify`` callback, once per visit:
right after the visitor's answer is classified (before the reply plays), or
when the visit fails. Sending happens on a background thread so the visit
isn't delayed; a snapshot of the visitor (from the perception) is attached when available.
With quick replies (quick_reply.py), ntfy notifications carry their buttons.

Backends: ntfy (self-hosted or ntfy.sh), and the app's own notifications (webpush.py).
Home Assistant notify can be added as another backend with the same
``send(notification, image)`` method.
"""

from __future__ import annotations

import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from email.header import Header
from typing import Protocol

from gatekeeper.eventlog import EventLog
from gatekeeper.interaction import Visit

log = logging.getLogger(__name__)

# classification -> (title, ntfy tags, ntfy priority 1-5)
STYLES = {
    "likely_delivery": ("Delivery at the {place}", ["package"], 3),
    "solicitor": ("Solicitor at the {place}", ["no_entry_sign"], 2),
    "service_visit": ("Service visit at the {place}", ["wrench"], 4),
    "cooperative_other": ("Visitor at the {place}", ["wave"], 4),
    "no_response": ("Someone at the {place}", ["bust_in_silhouette"], 3),
    "emergency": ("Emergency at the {place}", ["rotating_light"], 5),
    "law_enforcement": ("Law enforcement at the {place}", ["police_car"], 5),
    "civic": ("Political visitor at the {place}", ["ballot_box"], 3),
    "trick_or_treat": ("Trick-or-treaters at the {place}", ["jack_o_lantern"], 3),
}

# How a conversation with law enforcement ended (dialogue.py) -> title.
POLICE_TITLES = {
    "notified": "Law enforcement with a judge-signed warrant at the {place}",
    "asked_to_leave": "Law enforcement asked to leave the {place}",
    "asked_to_leave_twice": "Law enforcement didn't leave the {place}",
}

OUTCOME_TEXT = {
    "reply_failed": "the doorbell speaker didn't connect",
    "talkback_busy": "another visit was in progress",
    "owner_took_over": "you took over from the Live page",
    "owner_talking": "you were talking at the door",
    "talkback_failed": "the doorbell speaker didn't connect",
    "talkback_unavailable": "talkback isn't available",
    "timeout": "the visit timed out",
    "error": "an error occurred",
}


@dataclass
class Notification:
    title: str
    message: str
    tags: list[str] = field(default_factory=list)
    priority: int = 3
    # Quick reply buttons: (label, what the button posts).
    actions: list[tuple[str, str]] = field(default_factory=list)
    # Buttons that open a link on the phone (label, URL): Text 911, Call 911.
    links: list[tuple[str, str]] = field(default_factory=list)
    # The visit's event id: in the app (webpush.py), a visit's next notification replaces
    # this one, as the full story replaces a conversation's first alert.
    tag: str = ""


def _clock_time(ts, now: float | None = None) -> str:
    """When a package was left: the clock time if today, else with the weekday (within
    a week) or the date, so a package left days ago doesn't read as one left today."""
    if not ts:
        return "?"
    at, today = time.localtime(ts), time.localtime(time.time() if now is None else now)
    clock = time.strftime("%H:%M", at)
    if at[:3] == today[:3]:
        return clock
    if 0 <= (time.mktime(today) - ts) < 6 * 86400:
        return f"{time.strftime('%a', at)} {clock}"
    return f"{time.strftime('%b', at)} {at.tm_mday} {clock}"


def compose(visit: Visit) -> Notification:
    place = visit.camera.replace("_", " ")
    if visit.outcome == "package_delivered":
        return Notification(
            title=f"Package at the {place}",
            message=f"Left at {_clock_time(visit.details.get('since'))}.",
            tags=["package"],
            priority=3,
        )
    if visit.outcome == "package_picked_up" and (visit.details.get("threat") or {}).get("acted"):
        # threat.package_taken: only visitors came, none of the household.
        said = visit.details["threat"].get("said")
        return Notification(
            title=f"Package taken by a visitor at the {place}",
            message=f"It had been there since {_clock_time(visit.details.get('since'))}. "
            "Whoever took it didn't go inside"
            + (f'; they said: "{said}"' if said else "")
            + ". If you didn't expect a pickup, check the clip. The photo is of who came.",
            tags=["package", "warning"],
            priority=5,
        )
    if visit.outcome == "package_picked_up":
        return Notification(
            title=f"Package picked up at the {place}",
            message=f"It had been there since {_clock_time(visit.details.get('since'))}. "
            "The photo is of who came.",
            tags=["package", "arrow_up"],
            priority=4,
        )
    if visit.outcome == "entered":
        # Most likely the household coming home: low priority, so no sound.
        return Notification(
            title=f"Someone went inside by the {place}",
            message="Greeted, then went in without saying anything.",
            tags=["house"],
            priority=2,
        )
    if visit.outcome == "household":
        # Someone the owner enrolled, by their face: as quiet as going inside.
        name = visit.details.get("name") or "Someone you know"
        when = "after the greeting started" if visit.details.get("greeted") else "so not greeted"
        return Notification(
            title=f"{name} at the {place}",
            message=f"Recognized by face, {when}.",
            tags=["house"],
            priority=2,
        )
    if visit.outcome == "pressed_during_visit":
        knocked = visit.trigger == "knock"
        return Notification(
            title=f"{'A knock' if knocked else 'Doorbell pressed'} at the {place}",
            message=f"{'Knocked' if knocked else 'Pressed'} during or just after a visit "
            "Gatekeeper handled.",
            tags=["door" if knocked else "bell"],
            priority=4,
        )
    if visit.outcome in ("owner_took_over", "owner_talking") and visit.classification is None:
        return Notification(
            title=f"Someone at the {place}",
            message="You talked to them from the Live page; Gatekeeper stepped out."
            if visit.outcome == "owner_took_over"
            else "Not greeted: you were talking at the door.",
            tags=["speaking_head"],
            priority=3,
        )
    if visit.classification is None:
        reason = OUTCOME_TEXT.get(visit.outcome, visit.outcome)
        return Notification(
            title=f"Someone at the {place}",
            message=f"Gatekeeper couldn't talk to them: {reason}.",
            tags=["warning"],
            priority=4,
        )
    title, tags, priority = STYLES.get(visit.classification, STYLES["cooperative_other"])
    said = f'Said: "{visit.transcript}"' if visit.transcript else "No answer."
    if visit.trigger == "button":
        tags = ["bell", *tags]
    elif visit.trigger == "knock":
        tags = ["door", *tags]
        said = f"Knocked. {said}"

    if visit.stage == "alert":
        # Sent as soon as a conversation starts; the full story follows.
        return Notification(
            title=title.format(place=place),
            message=f"{said}\nGatekeeper is asking for their reason, warrant and ID. "
            "More when it's done.",
            tags=list(tags),
            priority=priority,
        )

    if visit.flow == "law_enforcement":
        title = POLICE_TITLES.get(visit.details.get("decision"), title)
    if visit.response:
        replied = f"Replied: {visit.response}"
    else:
        replied = f"Couldn't reply: {OUTCOME_TEXT.get(visit.outcome, visit.outcome)}."
    threat = visit.details.get("threat") or {}
    why = "; ".join(threat.get("reasons", []))
    if threat.get("acted") and threat.get("level", 0) >= 2:
        # threat.py: urgent, with the reasons, whatever the visitor said they were.
        urgent = threat["level"] >= 3
        return Notification(
            title=(
                f"Urgent: threatening visitor at the {place}"
                if urgent
                else f"Suspicious visitor at the {place}"
            ),
            message="\n".join([said, f"Why: {why}.", replied]),
            tags=["rotating_light" if urgent else "warning"],
            priority=5,
        )
    note = [f"Note: {why}."] if threat.get("acted") else []
    lines = [said, *note, *_conversation_lines(visit), replied]
    return Notification(
        title=title.format(place=place),
        message="\n".join(lines),
        tags=list(tags),
        priority=priority,
    )


def emergency_links(visit: Visit, address: str) -> list[tuple[str, str]]:
    """EMERGENCY_BUTTONS: for a suspicious visit (threat.py, acted on) or an emergency, a
    button that opens the phone's messages to 911 with the address and what happened
    (HOME_ADDRESS; the resident still taps send) and one that calls 911."""
    threat = visit.details.get("threat") or {}
    suspicious = threat.get("acted") and threat.get("level", 0) >= 2
    if visit.outcome.startswith("package_"):
        return []  # a package already gone isn't an emergency in progress
    if not (suspicious or visit.classification == "emergency"):
        return []
    if suspicious:
        body = (
            f"Suspicious person at my door at {address}: "
            f"{'; '.join(threat.get('reasons', []))}. My doorbell camera is recording."
        )
    else:
        body = f'Emergency reported at my door at {address}: "{visit.transcript[:120]}"'
    return links_911(address, body)


def links_911(address: str, body: str) -> list[tuple[str, str]]:
    """Text 911 (its messages opened with ``body``; only with HOME_ADDRESS), then Call 911."""
    links = []
    if address:
        links.append(("Text 911", "sms:911?body=" + urllib.parse.quote(body)))
    links.append(("Call 911", "tel:911"))
    return links


NOT_SAID = "(didn't say)"


def _conversation_lines(visit: Visit) -> list[str]:
    """What a conversation (dialogue.py) found out, for the notification."""
    d = visit.details
    if visit.flow == "civic":
        return [
            f'Who: "{d.get("identity") or NOT_SAID}"',
            f'Message: "{d.get("message") or "(none)"}"',
        ]
    if visit.flow != "law_enforcement":
        return []
    lines = []
    if "reason" in d:
        lines.append(f'Reason: "{d["reason"] or NOT_SAID}"')
    if "identity" in d:
        lines.append(f'Identified as: "{d["identity"] or NOT_SAID}"')
    if "warrant" in d:
        if not d["warrant"]:
            lines.append("Warrant: none.")
        elif d.get("judge_signed"):
            lines.append("Warrant: yes, signed by a judge, they say.")
        else:
            lines.append("Warrant: yes, but not signed by a judge (or they didn't say).")
    if d.get("photos"):
        lines.append(f"Photos of what they held up: {len(d['photos'])} (one attached).")
    if "left" in d:
        lines.append("Left when asked." if d["left"] else "Still there after being asked twice.")
    return lines


class Backend(Protocol):
    name: str

    def send(self, notification: Notification, image: bytes | None) -> None: ...


def _header(value: str) -> str:
    """HTTP header value; non-ASCII text is RFC 2047-encoded (ntfy decodes it)."""
    try:
        value.encode("ascii")
        return value
    except UnicodeEncodeError:
        return Header(value, "utf-8").encode()


class NtfyBackend:
    name = "ntfy"

    def __init__(
        self,
        url: str,
        topic: str,
        token: str = "",
        timeout: float = 5.0,
        reply_url: str = "",
        click_url: str = "",
    ) -> None:
        self.endpoint = f"{url.rstrip('/')}/{urllib.parse.quote(topic)}"
        self.token = token
        self.timeout = timeout
        # Where quick reply buttons post (the reply topic, as the phone reaches it).
        self.reply_url = reply_url
        # What tapping the notification opens: the web page's Live view.
        self.click_url = click_url

    def request(self, n: Notification, image: bytes | None) -> urllib.request.Request:
        headers = {
            "Title": _header(n.title),
            "Tags": ",".join(n.tags),
            "Priority": str(n.priority),
        }
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        if self.click_url:
            headers["Click"] = self.click_url
        # ntfy shows up to three buttons: 911 first, then the quick replies.
        buttons = [f'view, "{label}", {url}, clear=true' for label, url in n.links]
        if self.reply_url:
            buttons += [
                f'http, "{label}", {self.reply_url}, method=POST, body={body}, clear=true'
                for label, body in n.actions
            ]
        if buttons:
            headers["Actions"] = "; ".join(buttons[:3])
        if image:
            # The body is the attachment; ntfy reads the message from this
            # header and turns literal "\n" into newlines.
            headers["Message"] = _header(n.message.replace("\n", "\\n"))
            headers["Filename"] = "visitor.jpg"
            return urllib.request.Request(self.endpoint, image, headers, method="PUT")
        return urllib.request.Request(
            self.endpoint, n.message.encode("utf-8"), headers, method="POST"
        )

    def send(self, notification: Notification, image: bytes | None) -> None:
        with urllib.request.urlopen(self.request(notification, image), timeout=self.timeout):
            pass


class Notifier:
    def __init__(
        self,
        backends: Sequence[Backend],
        snapshot: Callable[[Visit], bytes | None] = lambda visit: None,
        clock: Callable[[], float] = time.monotonic,
        log_to: EventLog | None = None,
        actions: Callable[[Visit], list[tuple[str, str]]] = lambda visit: [],
        links: Callable[[Visit], list[tuple[str, str]]] = lambda visit: [],
    ) -> None:
        self.backends = list(backends)
        self._snapshot = snapshot
        # Quick reply buttons for a visit's notification (app.py), and link buttons
        # (emergency_links).
        self._actions = actions
        self._links = links
        self._clock = clock
        # One line per attempt (notifications.jsonl), so "was every visit
        # notified, and how fast" can be checked later.
        self._log_to = log_to
        self._executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="notify")

    def __call__(self, visit: Visit) -> None:
        if self.backends:
            self._executor.submit(self.send, replace(visit))

    def send(self, visit: Visit) -> None:
        started = self._clock()
        notification = compose(visit)
        notification.actions = self._actions(visit)
        notification.links = self._links(visit)
        notification.tag = visit.event_id
        image = None
        if visit.image is not None:  # e.g. a warrant held up to the camera
            try:
                image = visit.image.read_bytes()
            except OSError as e:
                log.warning("couldn't read %s: %s", visit.image, e)
        if image is None:
            image = self._snapshot(visit)
        for backend in self.backends:
            if not getattr(backend, "active", True):
                continue  # the app's notifications, with no phone to send to
            error = None
            try:
                backend.send(notification, image)
                log.info(
                    "notified via %s in %.2f s: %s%s",
                    backend.name,
                    self._clock() - started,
                    notification.title,
                    " (with snapshot)" if image else "",
                )
            except Exception as e:
                error = str(e)
                log.error("notification via %s failed: %s", backend.name, e)
            if self._log_to:
                self._log_to.append({
                    "ts": time.time(),
                    "event_id": visit.event_id,
                    "backend": backend.name,
                    "ok": error is None,
                    "seconds": round(self._clock() - started, 3),
                    "title": notification.title,
                    "snapshot": bool(image),
                    "error": error,
                })
