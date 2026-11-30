"""The web page away from home through the relay (tunnel.py)."""

import asyncio
import base64
import logging
import socket
import ssl
import struct
import sys
import threading
import time
from types import SimpleNamespace

import pytest

pytest.importorskip("snitun")

from cryptography.fernet import Fernet  # noqa: E402

from gatekeeper import app, tls, tunnel, web  # noqa: E402
from gatekeeper.hubname import Stop  # noqa: E402
from gatekeeper.logins import Guard  # noqa: E402

PASSWORD = "a long enough password"
NO_PLUS = "the name service refused: this hub has no Cloud Plus"


def test_a_password_fit_for_the_internet():
    assert not tunnel.strong("porch-light")  # 11 characters
    assert tunnel.strong("porch-lights")
    assert tunnel.strong(PASSWORD)


def test_the_tunnel_needs_a_hub_name_relay_on_and_a_strong_password(monkeypatch, caplog):
    started = []

    class Tunnel:
        def __init__(self, service, hand_over):
            started.append((service, hand_over))

        def start(self):
            return self

    monkeypatch.setattr(tunnel, "Tunnel", Tunnel)
    hub_name = SimpleNamespace(service=lambda: None)
    server = SimpleNamespace(process_request=lambda sock, address: None)

    def settings(password=PASSWORD, relay=True):
        return SimpleNamespace(web_password=SimpleNamespace(get_secret_value=lambda: password),
                               relay=relay)  # fmt: skip

    assert app.start_tunnel(settings(), None, server) is None  # no hub name
    assert app.start_tunnel(settings(relay=False), hub_name, server) is None  # RELAY=0
    assert app.start_tunnel(settings("porch-light"), hub_name, server) is None
    assert "relay: off: the web page's password is shorter than 12 characters" in caplog.text
    assert not started
    assert app.start_tunnel(settings(), hub_name, server) is not None
    assert started == [(hub_name.service, server.process_request)]


class Peer:
    """SniTun's ClientPeer, standing in: what it was started with, and closing on demand."""

    started = []

    def __init__(self, host, port):
        self.where = (host, port)
        self.closed = asyncio.get_running_loop().create_future()

    async def start(self, connector, token, aes_key, aes_iv, protocol_version, cipher):
        Peer.started.append((self.where, token, len(aes_key), protocol_version, cipher))

    def wait(self):
        return self.closed

    async def stop(self):
        if not self.closed.done():
            self.closed.set_result(None)


def a_pass(until):
    return {"relay": "relay.hubs.example", "port": 443, "token": "gAAAA-token",
            "aes_key": "00" * 32, "aes_iv": "00" * 16, "protocol_version": 2,
            "cipher": "aes-gcm-siv", "until": until}  # fmt: skip


def test_without_cloud_plus_it_asks_again_later_then_connects(monkeypatch, caplog):
    caplog.set_level(logging.INFO, logger="gatekeeper.tunnel")
    monkeypatch.setattr(tunnel, "RECHECK", 0.05)
    answers = [Stop(NO_PLUS), Stop(NO_PLUS), a_pass(time.time() + 3600)]

    routes = []

    class Service:
        def tunnel(self):
            answer = answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        def route(self, via):
            routes.append(via)

    Peer.started = []

    async def main():
        t = tunnel.Tunnel(lambda: Service(), lambda sock, address: None, peer=Peer)
        stop = asyncio.Event()
        task = asyncio.create_task(t.run(stop))
        for _ in range(100):
            if t.up:
                break
            await asyncio.sleep(0.02)
        up = t.up
        stop.set()
        await task
        return up

    assert asyncio.run(main())
    assert Peer.started == [(("relay.hubs.example", 443), b"gAAAA-token", 32, 2, "aes-gcm-siv")]
    off = [r.getMessage() for r in caplog.records if r.getMessage().startswith("relay: off")]
    assert off == [f"relay: off ({NO_PLUS}); asking again in an hour"]  # once, not each time
    assert "relay: tunnel up through relay.hubs.example" in caplog.text
    assert routes == ["relay"]  # the hub's name points at the relay once it's up


@pytest.mark.skipif(sys.platform == "win32", reason="SniTun's relay runs on Linux only")
def test_a_phone_reaches_the_page_through_the_relay(tmp_path, monkeypatch, caplog):
    """End to end: SniTun's own relay and client, the name service's passes, and the web
    page's server with its TLS. The phone connects over IPv6, so its address can't be
    mistaken for the tunnel's own (127.0.0.1)."""
    from snitun.server.run import SniTunServerSingle

    from hubnames.service import NameService, Relay
    from hubnames.store import Store

    caplog.set_level(logging.INFO, logger="gatekeeper.tunnel")
    zone = "hubs.example"
    key = Fernet.generate_key().decode()
    store = Store(tmp_path / "hubnames.db")
    relay_settings = Relay(f"relay.{zone}", (key,), "turn-secret")
    names = NameService(store, SimpleNamespace(zone=zone), relay=relay_settings)
    hub = store.register(store.new_claims(1)[0], b"k" * 32)
    name = f"{hub.id}.{zone}"
    store.set_plus(hub.id, time.time() + 86400)

    probe = socket.socket(socket.AF_INET6)
    probe.bind(("::1", 0))
    port = probe.getsockname()[1]
    probe.close()

    routes = []

    class Service:
        def tunnel(self):
            return {**names.tunnel(hub.id), "relay": "::1", "port": port}

        def route(self, via):
            routes.append(via)

    guard = Guard()
    server = web.serve(
        web.FacesPage(tmp_path / "faces", enabled=True, candidate_days=14),
        PASSWORD,
        port=0,
        tls=tls.server_context(*tls.certificate(tmp_path / "web-tls", [name])),
        hosts=web.Hosts([name]),
        guard=guard,
    )
    # A new tunnel every half second: renewals must go unnoticed.
    monkeypatch.setattr(tunnel, "RENEW_BEFORE", 3600.0)
    monkeypatch.setattr(tunnel, "MIN_RENEW", 0.5)
    phone_tls = ssl.create_default_context()
    phone_tls.check_hostname, phone_tls.verify_mode = False, ssl.CERT_NONE

    async def ask(path, auth=None):
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection("::1", port, ssl=phone_tls, server_hostname=name), 10
        )
        head = f"GET {path} HTTP/1.0\r\nHost: {name}\r\n"
        if auth:
            head += "Authorization: Basic " + base64.b64encode(auth.encode()).decode() + "\r\n"
        writer.write((head + "\r\n").encode())
        await writer.drain()
        answer = await asyncio.wait_for(reader.read(), 10)
        writer.close()
        return answer

    async def main():
        relay = SniTunServerSingle([key], host="::1", port=port)
        await relay.start()
        stop = asyncio.Event()
        t = tunnel.Tunnel(lambda: Service(), server.process_request)
        running = asyncio.create_task(t.run(stop))
        try:
            for _ in range(100):
                if t.up:
                    break
                await asyncio.sleep(0.05)
            assert t.up
            page = await ask("/login")
            assert page.startswith(b"HTTP/1.0 200") and b"type=password" in page
            # The phone's own address reaches the login limit, not the tunnel's.
            for _ in range(Guard.PER_ADDRESS):
                await ask("/", auth="a:guess")
            assert guard.wait("::1") > 0 and guard.wait("127.0.0.1") == 0
            # Through several renewals, a phone keeps getting through.
            for _ in range(6):
                await asyncio.sleep(0.3)
                assert (await ask("/login")).startswith(b"HTTP/1.0 200")
            assert len(relay._peers._peers) == 1
        finally:
            stop.set()
            await running
            await relay.stop()
            server.shutdown()
            server.server_close()

    asyncio.run(main())
    assert caplog.text.count("relay: tunnel up through") == 1  # renewals aren't logged
    assert routes == ["relay"]  # pointed at the relay once, not at each renewal


def test_a_closed_tunnel_sends_the_name_home_until_it_reconnects(monkeypatch):
    monkeypatch.setattr(tunnel, "RETRY", (0.05,))
    routes, peers = [], []

    class Service:
        def tunnel(self):
            return a_pass(time.time() + 3600)

        def route(self, via):
            routes.append(via)

    class Closing(Peer):
        def __init__(self, host, port):
            super().__init__(host, port)
            peers.append(self)

    async def main():
        t = tunnel.Tunnel(lambda: Service(), lambda sock, address: None, peer=Closing)
        stop = asyncio.Event()
        task = asyncio.create_task(t.run(stop))
        while not t.up:
            await asyncio.sleep(0.01)
        peers[0].closed.set_result(None)  # the relay went away
        while len(peers) < 2 or not t.up:
            await asyncio.sleep(0.01)
        stop.set()
        await task

    asyncio.run(main())
    assert routes == ["relay", "home", "relay"]


class Stun:
    """A STUN server on 127.0.0.1 that says each Binding request comes from ``address``
    (XOR-MAPPED-ADDRESS, or the old MAPPED-ADDRESS with ``plain``)."""

    def __init__(self, address="1.2.3.4", plain=False, answer=True):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.asked = 0
        raw = socket.inet_aton(address)
        if plain:
            self.attribute = struct.pack("!HHBBH", 0x0001, 8, 0, 1, 50000) + raw
        else:
            xor = bytes(
                a ^ b for a, b in zip(raw, struct.pack("!I", tunnel.STUN_COOKIE), strict=True)
            )
            self.attribute = struct.pack("!HHBBH", 0x0020, 8, 0, 1, 50000 ^ 0x2112) + xor
        self.answer = answer
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                data, where = self.sock.recvfrom(2048)
            except OSError:
                return
            self.asked += 1
            if not self.answer or data[:2] != b"\x00\x01":
                continue
            # Another request's answer first: it must be ignored.
            other = struct.pack("!HHI", 0x0101, len(self.attribute), tunnel.STUN_COOKIE)
            self.sock.sendto(other + b"x" * 12 + self.attribute, where)
            head = struct.pack("!HHI", 0x0101, len(self.attribute), tunnel.STUN_COOKIE)
            self.sock.sendto(head + data[8:20] + self.attribute, where)

    def close(self):
        self.sock.close()


def test_the_homes_public_address_from_the_relays_stun_server():
    for plain in (False, True):
        server = Stun("1.2.3.4", plain=plain)
        assert tunnel.public_address("127.0.0.1", server.port) == "1.2.3.4"
        server.close()
    silent = Stun(answer=False)
    assert tunnel.public_address("127.0.0.1", silent.port, timeout=0.05, tries=2) == ""
    assert silent.asked == 2
    silent.close()
    assert tunnel.public_address("no-such-host.invalid") == ""


def test_the_stun_server_is_the_one_among_the_turn_urls():
    urls = ["stun:relay.hubs.example:3478", "turn:relay.hubs.example:3478?transport=udp"]
    assert tunnel._stun(urls) == ("relay.hubs.example", 3478)
    assert tunnel._stun(["stun:relay.hubs.example"]) == ("relay.hubs.example", 3478)
    assert tunnel._stun(["turn:relay.hubs.example:3478"]) is None


def test_live_gets_turn_credentials_and_the_public_address_while_the_tunnel_is_up(caplog):
    caplog.set_level(logging.INFO, logger="gatekeeper.tunnel")
    server = Stun("1.2.3.4")
    now = [1_000_000.0]
    asked = []

    class Service:
        def turn(self):
            asked.append(now[0])
            if len(asked) == 2:
                raise Stop(NO_PLUS)
            return {"urls": [f"stun:127.0.0.1:{server.port}", "turn:127.0.0.1:3478"],
                    "username": f"{int(now[0]) + 4 * 3600}:hub", "credential": "c2VjcmV0",
                    "until": now[0] + 4 * 3600}  # fmt: skip

    t = tunnel.Tunnel(lambda: Service(), lambda sock, address: None, clock=lambda: now[0])
    assert t.ice() is None  # no tunnel yet
    t._client, t.up = Service(), True
    ice = t.ice()
    assert ice == {
        "servers": [{"urls": [f"stun:127.0.0.1:{server.port}", "turn:127.0.0.1:3478"],
                     "username": "1014400:hub", "credential": "c2VjcmV0"}],
        "address": "1.2.3.4",
    }  # fmt: skip
    assert "relay: Live away from home goes through the relay" in caplog.text

    now[0] += 300  # the same credentials, and no new lookup yet
    assert t.ice() == ice and len(asked) == 1 and server.asked == 1

    now[0] += 3 * 3600  # under TURN_LEFT left: new ones; the service refuses
    assert t.ice() is None and len(asked) == 2
    assert "no TURN credentials for Live away from home" in caplog.text
    now[0] += 30
    assert t.ice() is None and len(asked) == 2  # not asked again so soon
    now[0] += tunnel.ICE_RETRY
    assert t.ice()["servers"][0]["username"] == f"{int(now[0]) + 4 * 3600}:hub"
    assert server.asked == 2  # the address is looked up again after ADDRESS_RECHECK

    t.up = False
    assert t.ice() is None
    server.close()


def test_without_the_public_address_live_still_gets_turn(monkeypatch, caplog):
    monkeypatch.setattr(tunnel, "public_address", lambda host, port: "")

    class Service:
        def turn(self):
            return {"urls": ["stun:relay.hubs.example:3478"], "username": "u",
                    "credential": "c", "until": time.time() + 4 * 3600}  # fmt: skip

    t = tunnel.Tunnel(lambda: Service(), lambda sock, address: None)
    t._client, t.up = Service(), True
    assert t.ice()["address"] == ""
    assert "didn't give the home's public address" in caplog.text
