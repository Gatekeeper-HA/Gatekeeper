"""The Live page (``live/`` on the web page): the door now, with sound, in the browser.

The browser and go2rtc talk WebRTC: the browser's offer comes to Gatekeeper (behind the
web page's password, with the page's token), which hands it to go2rtc's API and returns
its answer, so go2rtc's API stays unpublished. Only go2rtc's WebRTC port carries the
video and sound to the browser, on the home network.

The camera's own audio is AAC, which WebRTC can't carry: the live streams in go2rtc take
the video straight from the camera's stream and only the audio through ffmpeg, as Opus
(``ffmpeg:<camera>_sub#audio=opus``, listed first), so they usually start in well under a
second; go2rtc answers once ffmpeg is up. The
low-resolution stream is the default: it plays everywhere and is light on a phone; "HD" is
the full-resolution one.

Away from home (Cloud Plus; tunnel.py, ``Tunnel.ice``): the page gives the browser the
relay's STUN and TURN servers, with short-lived credentials, and Gatekeeper adds the home's
public address to go2rtc's answer (``with_address``). A phone that can't reach the hub
directly then relays through TURN to that address. The TURN server only sends on to
addresses the phone asked for, and never to private ones, so without it the phone would have
nowhere to send. The video stays encrypted end to end (DTLS-SRTP). Without Cloud Plus,
nothing changes: no STUN lookups, no TURN.

Talking back: the resident's microphone goes to the doorbell's speaker over a second
WebRTC connection, to go2rtc's talk stream (the one Gatekeeper speaks through). Browsers
give the microphone only to an HTTPS page (``WEB_TLS``). The moment they start, Gatekeeper
steps out: the visit it's having ends at once, and it greets nobody while they talk. The
page renews that every ``RENEW_SECONDS`` while they talk; if it stops (the page closed),
Gatekeeper is back ``LEASE_SECONDS`` later.
"""

from __future__ import annotations

import html
import ipaddress
import json
import logging
import time
import urllib.parse
import urllib.request

log = logging.getLogger(__name__)

MAX_SDP = 64 * 1024
LEASE_SECONDS = 30.0
RENEW_SECONDS = 10
SRFLX_PRIORITY = (100 << 24) | (65535 << 8) | 255  # RFC 8445's for a server-reflexive one


def with_address(answer: str, address: str) -> str:
    """go2rtc's ``answer``, with a candidate at the home's public ``address`` after each of
    its UDP candidates on a home-network IPv4 address, on the same port."""
    nl = "\r\n" if "\r\n" in answer else "\n"
    out = []
    for line in answer.split(nl):
        out.append(line)
        parts = line.split()
        if not line.startswith("a=candidate:") or len(parts) < 8:
            continue
        foundation, component, transport, _, host, port, typ, kind = parts[:8]
        if transport.lower() != "udp" or typ != "typ" or kind != "host":
            continue
        try:
            if not ipaddress.IPv4Address(host).is_private:
                continue
        except ValueError:  # IPv6, or a name
            continue
        if f" {address} {port} typ " in answer:
            continue
        out.append(
            f"a=candidate:s{foundation[len('a=candidate:') :]} {component} udp {SRFLX_PRIORITY} "
            f"{address} {port} typ srflx raddr {host} rport {port}"
        )
    return nl.join(out)


LIVE_STYLE = """
video { width: 100%; max-width: 960px; background: #000; border-radius: 6px; display: block; }
details.more { margin-top: 2em; } details.more summary { cursor: pointer; color: #555; }
a.call { display: inline-block; margin: 8px 8px 0 0; padding: 8px 14px; border-radius: 6px;
  color: #fff; background: #c62828; text-decoration: none; }
"""


class LivePage:
    """The Live page; ``offer(sdp, hd)`` asks go2rtc for the stream and returns its answer;
    ``talk(sdp)`` does the same for the resident's microphone, after Gatekeeper (``owner``:
    the Interaction, with ``step_out`` and ``owner_talks``) steps out."""

    token = ""  # set by web.serve: one token for every page
    relay = None  # set by app.py with Cloud Plus: the relay's tunnel (tunnel.Tunnel.ice)

    def __init__(
        self,
        go2rtc_api: str,
        stream: str,
        hd_stream: str,
        talk_stream: str | None = None,
        owner=None,
        timeout: float = 20.0,  # go2rtc starts the stream's ffmpeg first: usually < 1 s
        emergency: list[tuple[str, str]] | None = None,
    ) -> None:
        self.go2rtc_api = go2rtc_api.rstrip("/")
        self.stream, self.hd_stream, self.talk_stream = stream, hd_stream, talk_stream
        self.owner = owner
        self.timeout = timeout
        # EMERGENCY_BUTTONS: Call 911 and Text 911 (notify.links_911), out of the way under
        # More. A notification puts them first only when Gatekeeper thinks it's an emergency
        # or a suspicious visitor; this is for anything it didn't catch.
        self.emergency = emergency or []

    def talk(self, sdp: str) -> str:
        """The resident starts talking: Gatekeeper steps out at once, then go2rtc's answer
        for the doorbell's speaker."""
        if self.talk_stream is None:
            raise ValueError("Talking back isn't set up.")
        if not sdp.startswith("v=0") or len(sdp) > MAX_SDP:
            raise ValueError("That isn't a WebRTC offer.")
        stopped = self.owner.step_out(LEASE_SECONDS) if self.owner is not None else None
        log.info(
            "the resident is talking at the door%s",
            f": visit {stopped} stopped" if stopped else "",
        )
        return self._relayed(self._answer(self.talk_stream, sdp))

    def talking(self, still: bool) -> None:
        """The page renews the resident's talking (``still``), or says they're done."""
        if self.owner is not None:
            self.owner.owner_talks(LEASE_SECONDS if still else 0)
        if not still:
            log.info("the resident stopped talking at the door")

    def offer(self, sdp: str, hd: bool = False) -> str:
        """go2rtc's answer to the browser's offer; ValueError if there isn't one."""
        if not sdp.startswith("v=0") or len(sdp) > MAX_SDP:
            raise ValueError("That isn't a WebRTC offer.")
        started = time.monotonic()
        answer = self._relayed(self._answer(self.hd_stream if hd else self.stream, sdp))
        log.info(
            "live view started (%s; go2rtc answered in %.1f s)",
            "HD" if hd else "low resolution",
            time.monotonic() - started,
        )
        return answer

    def _ice(self) -> dict | None:
        """The relay's ICE servers and the home's public address (tunnel.Tunnel.ice), or
        None: no Cloud Plus, or the tunnel is down."""
        if self.relay is None:
            return None
        try:
            return self.relay.ice()
        except Exception as e:  # noqa: BLE001 (Live still works at home)
            log.warning("live view: no relay for away from home (%s)", e)
            return None

    def _relayed(self, answer: str) -> str:
        """go2rtc's answer, plus the home's public address with Cloud Plus."""
        ice = self._ice()
        return with_address(answer, ice["address"]) if ice and ice["address"] else answer

    def _answer(self, src: str, sdp: str) -> str:
        url = f"{self.go2rtc_api}/api/webrtc?src={urllib.parse.quote(src)}"
        req = urllib.request.Request(
            url, data=sdp.encode(), headers={"Content-Type": "application/sdp"}, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                answer = resp.read().decode()
        except Exception as e:
            log.warning("live view: go2rtc didn't answer for %s: %s", src, e)
            raise ValueError("The camera's stream isn't available right now.") from None
        return answer

    def _more(self) -> list[str]:
        if not self.emergency:
            return []
        e = html.escape
        # Call first: with no visit to describe, the text says only where.
        links = sorted(self.emergency, key=lambda link: not link[1].startswith("tel:"))
        return [
            "<details class=more><summary>More</summary><p>",
            *(f'<a class=call href="{e(url)}">{e(label)}</a> ' for label, url in links),
            "</p><p class=note>For an emergency Gatekeeper didn't catch. Text 911 opens your "
            "messages with your address: you still tap send.</p></details>"
            if any(url.startswith("sms:") for _, url in links)
            else "</p></details>",
        ]

    def render(self, message: str = "", error: str = "") -> str:
        from gatekeeper.csp import style
        from gatekeeper.web import STYLE, app_head, nav

        e = html.escape
        ice = self._ice()
        servers = json.dumps(ice["servers"] if ice else [])
        where = (
            "at home straight from the hub, away from home through Gatekeeper's relay"
            if ice
            else "on your home network"
        )
        return "\n".join(
            [
                "<!doctype html><html lang=en><head><meta charset=utf-8>",
                '<meta name=viewport content="width=device-width, initial-scale=1">',
                f"<title>Live</title>{style(STYLE + LIVE_STYLE)}{app_head('live')}",
                "</head>",
                f'<body data-token="{e(self.token)}" data-renew="{RENEW_SECONDS}" '
                f'data-ice="{e(servers)}">',
                nav("live"),
                "<h1>Live</h1>",
                *([f"<p class=error role=alert>{e(error)}</p>"] if error else []),
                "<video id=video autoplay playsinline muted></video>",
                "<p><span id=state class=note>Starting...</span></p>",
                "<p><button id=talk type=button>Talk</button>"
                "<button id=sound type=button>Sound on</button>"
                "<button id=sd type=button>Normal</button>"
                "<button id=hd type=button>HD</button></p>",
                f"<p class=note>The door now, with sound, {where}. HD is the "
                "camera's full resolution: heavier on a phone. While you talk, Gatekeeper "
                "steps out of any conversation at the door and greets nobody.</p>",
                *self._more(),
                '<script src="../live.js"></script></body></html>',
            ]
        )
