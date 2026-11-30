import base64
import html
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from gatekeeper import web
from gatekeeper.live import LivePage, with_address

PASSWORD = "porch-light"
OFFER = "v=0\r\no=- 1 1 IN IP4 0.0.0.0\r\ns=-\r\nm=video 9 UDP/TLS/RTP/SAVPF 96\r\n"


class Go2rtc:
    """go2rtc's API as far as the Live page uses it: POST /api/webrtc?src=<stream>."""

    def __init__(self, streams=("front_door_live", "front_door_live_hd", "front_door_talk")):
        self.asked = []
        self.answer = None  # go2rtc's answer, if not the made-up one
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                src = self.path.split("src=", 1)[-1]
                outer.asked.append((src, body))
                if src not in streams:
                    self.send_response(404)
                    self.end_headers()
                    return
                answer = (outer.answer or f"v=0\r\ns=answer for {src}\r\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/sdp")
                self.send_header("Content-Length", str(len(answer)))
                self.end_headers()
                self.wfile.write(answer)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"


@pytest.fixture
def go2rtc():
    g = Go2rtc()
    yield g
    g.server.shutdown()


def test_the_offer_goes_to_go2rtc_for_the_stream_asked(go2rtc):
    live = LivePage(go2rtc.url, "front_door_live", "front_door_live_hd")
    assert live.offer(OFFER) == "v=0\r\ns=answer for front_door_live\r\n"
    assert live.offer(OFFER, hd=True).endswith("answer for front_door_live_hd\r\n")
    assert go2rtc.asked == [("front_door_live", OFFER), ("front_door_live_hd", OFFER)]
    with pytest.raises(ValueError, match="isn't a WebRTC offer"):
        live.offer("<script>")
    with pytest.raises(ValueError, match="isn't available"):
        LivePage(go2rtc.url, "no_such_stream", "x").offer(OFFER)


def test_the_live_page_on_the_web(tmp_path, go2rtc):
    faces = web.FacesPage(tmp_path / "faces", enabled=True, candidate_days=14)
    live = LivePage(go2rtc.url, "front_door_live", "front_door_live_hd")
    server = web.serve(faces, PASSWORD, port=0, live=live)
    base = f"http://127.0.0.1:{server.server_address[1]}/"
    auth = "Basic " + base64.b64encode(f"x:{PASSWORD}".encode()).decode()

    def request(path, data=None, headers=None):
        req = urllib.request.Request(
            base + path, data=data, headers={"Authorization": auth, **(headers or {})}
        )
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    try:
        status, body = request("live/")
        assert status == 200 and "<h1>Live</h1>" in body and "<video id=video" in body
        assert f'data-token="{faces.token}"' in body and "<strong>Live</strong>" in body
        token = {"X-Token": faces.token, "Content-Type": "application/sdp"}
        assert request("live/offer?hd=1", OFFER.encode(), token) == (
            200,
            "v=0\r\ns=answer for front_door_live_hd\r\n",
        )
        status, body = request("live/offer", OFFER.encode(), {"X-Token": "stale"})
        assert status == 403 and "reload" in body
        status, body = request("live/offer", b"hello", token)
        assert status == 400 and "isn't a WebRTC offer" in body
        req = urllib.request.Request(base + "live/offer", data=OFFER.encode(), headers=token)
        with pytest.raises(urllib.error.HTTPError) as no_password:
            urllib.request.urlopen(req)
        assert no_password.value.code == 401
    finally:
        server.shutdown()


def test_911_is_out_of_the_way_under_more():
    from gatekeeper.notify import links_911

    plain = LivePage("http://go2rtc", "a", "b").render()
    assert "<details" not in plain and "911" not in plain  # EMERGENCY_BUTTONS off

    links = links_911("12 Elm Street", "I need help at my door at 12 Elm Street.")
    page = LivePage("http://go2rtc", "a", "b", emergency=links).render()
    more = page[page.index("<details class=more>") :]
    assert more.index('href="tel:911"') < more.index('href="sms:911?body=I%20need%20help')
    assert page.index("<details class=more>") > page.index("<video")  # after everything
    assert "you still tap send" in more

    only_call = LivePage("http://go2rtc", "a", "b", emergency=links_911("", "")).render()
    assert 'href="tel:911"' in only_call and "sms:" not in only_call


def test_the_live_streams_default_to_the_cameras():
    from gatekeeper.config import Settings

    s = Settings(camera_name="back_door")
    assert (s.live_stream, s.live_hd_stream) == ("back_door_live", "back_door_live_hd")


class Owner:
    """The Interaction, as the Live page sees it."""

    def __init__(self):
        self.calls = []

    def step_out(self, seconds):
        self.calls.append(("step_out", seconds))
        return "1727712000.123456-abc123"

    def owner_talks(self, seconds):
        self.calls.append(("owner_talks", seconds))


def test_talking_steps_gatekeeper_out_first(go2rtc):
    owner = Owner()
    live = LivePage(go2rtc.url, "front_door_live", "front_door_live_hd", "front_door_talk", owner)
    assert live.talk(OFFER).endswith("answer for front_door_talk\r\n")
    assert owner.calls == [("step_out", 30.0)] and go2rtc.asked[-1][0] == "front_door_talk"
    live.talking(True)
    live.talking(False)
    assert owner.calls[1:] == [("owner_talks", 30.0), ("owner_talks", 0)]
    with pytest.raises(ValueError, match="isn't set up"):
        LivePage(go2rtc.url, "a", "b").talk(OFFER)


def test_talking_on_the_web(tmp_path, go2rtc):
    owner = Owner()
    faces = web.FacesPage(tmp_path / "faces", enabled=True, candidate_days=14)
    live = LivePage(go2rtc.url, "front_door_live", "front_door_live_hd", "front_door_talk", owner)
    server = web.serve(faces, PASSWORD, port=0, live=live)
    base = f"http://127.0.0.1:{server.server_address[1]}/"
    auth = "Basic " + base64.b64encode(f"x:{PASSWORD}".encode()).decode()

    def post(path, data=b"", token=None):
        headers = {"Authorization": auth, "X-Token": token or faces.token}
        req = urllib.request.Request(base + path, data=data, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req) as r:
                return r.status, r.read().decode()
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode()

    try:
        assert post("live/talk", OFFER.encode())[0] == 200
        assert post("live/talk/alive") == (204, "")
        assert post("live/talk/end") == (204, "")
        assert post("live/talk/alive", token="stale")[0] == 403
        assert owner.calls == [("step_out", 30.0), ("owner_talks", 30.0), ("owner_talks", 0)]
    finally:
        server.shutdown()


# go2rtc's answer as it comes (its home-network candidates, BUNDLE: only on the first m=).
ANSWER = "\r\n".join([
    "v=0", "o=- 1 1 IN IP4 0.0.0.0", "s=-", "t=0 0", "a=group:BUNDLE 0 1",
    "m=video 9 UDP/TLS/RTP/SAVPF 99", "c=IN IP4 0.0.0.0", "a=setup:active", "a=mid:0",
    "a=ice-ufrag:abcd", "a=ice-pwd:efghijklmnopqrstuvwx",
    "a=candidate:2415873111 1 tcp 1671430142 192.168.1.20 8555 typ host tcptype passive",
    "a=candidate:839663031 1 udp 2130706429 192.168.1.20 8555 typ host",
    "a=candidate:839663032 1 udp 2130706428 fd00::5 8555 typ host",
    "m=audio 9 UDP/TLS/RTP/SAVPF 96", "c=IN IP4 0.0.0.0", "a=mid:1", "",
])  # fmt: skip
SRFLX = (
    "a=candidate:s839663031 1 udp 1694498815 1.2.3.4 8555 typ srflx raddr 192.168.1.20 rport 8555"
)


def test_the_homes_public_address_follows_its_home_network_udp_candidate():
    relayed = with_address(ANSWER, "1.2.3.4")
    lines = relayed.split("\r\n")
    host = lines.index("a=candidate:839663031 1 udp 2130706429 192.168.1.20 8555 typ host")
    assert lines[host + 1] == SRFLX
    assert relayed.count("typ srflx") == 1  # not for TCP, not for IPv6
    assert relayed.endswith("a=mid:1\r\n")
    assert with_address(relayed, "1.2.3.4") == relayed  # once only
    assert with_address(ANSWER.replace("\r\n", "\n"), "1.2.3.4").count("\n" + SRFLX) == 1
    assert with_address("v=0\r\ns=-\r\n", "1.2.3.4") == "v=0\r\ns=-\r\n"


class Relay:
    """tunnel.Tunnel as the Live page uses it."""

    def __init__(self, ice):
        self._ice = ice

    def ice(self):
        if isinstance(self._ice, Exception):
            raise self._ice
        return self._ice


SERVERS = [{"urls": ["stun:relay.hubs.example:3478", "turn:relay.hubs.example:3478"],
            "username": "1:hub", "credential": "c/2+"}]  # fmt: skip


def test_with_cloud_plus_live_goes_through_the_relay_away_from_home(go2rtc):
    go2rtc.answer = ANSWER
    live = LivePage(go2rtc.url, "front_door_live", "front_door_live_hd", "front_door_talk")
    assert 'data-ice="[]"' in live.render() and "on your home network" in live.render()
    assert live.offer(OFFER) == ANSWER  # no relay: go2rtc's answer as it is

    live.relay = Relay({"servers": SERVERS, "address": "1.2.3.4"})
    page = live.render()
    assert 'data-ice="' + html.escape(json.dumps(SERVERS)) + '"' in page
    assert "away from home through Gatekeeper's relay" in page
    assert SRFLX in live.offer(OFFER)
    assert SRFLX in live.talk(OFFER)

    live.relay = Relay({"servers": SERVERS, "address": ""})  # the STUN server didn't say
    assert live.offer(OFFER) == ANSWER
    live.relay = Relay(RuntimeError("down"))  # never breaks Live at home
    assert 'data-ice="[]"' in live.render() and live.offer(OFFER) == ANSWER
