"""Entry point: wire the perception's person events (Frigate, today) to visits."""

from __future__ import annotations

import logging
import os
import signal
import threading
import time
from collections.abc import Callable
from urllib.parse import quote

import paho.mqtt.client as mqtt

from gatekeeper import __version__, occasions, threat
from gatekeeper.audio import Synthesizer, Transcriber, presynth_all
from gatekeeper.audio_tap import AudioTap
from gatekeeper.button import DoorbellButton
from gatekeeper.config import SAVED_SETTINGS, Settings, saved_settings
from gatekeeper.config import load as load_settings
from gatekeeper.eventlog import EventLog
from gatekeeper.frigate import FrigatePerception
from gatekeeper.health import Health, serve
from gatekeeper.interaction import HOUSEHOLD_OUTCOMES, Interaction, Visit
from gatekeeper.logs import setup_logging
from gatekeeper.notify import Notifier, NtfyBackend, emergency_links, links_911
from gatekeeper.packages import Baselines, PackageModel, PackageWatcher
from gatekeeper.perception import Perception
from gatekeeper.publish import QUICK_REPLY_TOPIC, Publisher
from gatekeeper.quick_reply import NtfyReplies, QuickReplies
from gatekeeper.recording import Clips
from gatekeeper.retention import Retention
from gatekeeper.sessions import SessionTracker
from gatekeeper.zones import Zones, ZonesPage, ZoneStore

log = logging.getLogger(__name__)


def ensure_dirs(settings: Settings) -> None:
    for d in (settings.in_dir, settings.out_dir, settings.snapshot_dir, settings.log_dir):
        d.mkdir(parents=True, exist_ok=True)


def build_mqtt_client(
    settings: Settings,
    *,
    health: Health | None = None,
    on_connected: Callable[[], None] | None = None,
    commands: dict[str, Callable[[bytes], None]] | None = None,
) -> mqtt.Client:
    """``commands``: a handler for each topic to follow (the perception's events, quick
    replies), by topic; it gets the payload."""
    commands = commands or {}
    client = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2)
    if settings.mqtt_username:
        client.username_pw_set(settings.mqtt_username, settings.mqtt_password.get_secret_value())

    def on_connect(client, userdata, flags, reason_code, properties=None):
        if getattr(reason_code, "is_failure", reason_code != 0):
            log.error("MQTT connection refused: %s", reason_code)
            return
        log.info("connected to MQTT rc=%s", reason_code)
        for topic in commands:
            client.subscribe(topic)
        if health:
            health.mqtt_connected = True
        if on_connected:
            on_connected()

    def on_disconnect(client, userdata, flags, reason_code, properties=None):
        log.warning("disconnected from MQTT: %s", reason_code)
        if health:
            health.mqtt_connected = False

    def on_message(client, userdata, msg):
        try:
            handler = commands.get(msg.topic)
            if handler:
                handler(msg.payload)
        except Exception:
            log.exception("error handling MQTT message on %s", msg.topic)

    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message
    return client


def build_notify_backends(settings: Settings, push=None) -> list:
    """ntfy (NTFY_URL), and ``push``: the app's own notifications (webpush.WebPush)."""
    backends = [push] if push else []
    if settings.ntfy_url:
        reply_url = ""
        if settings.quick_reply_list:
            reply_url = "/".join(
                (settings.ntfy_public_url.rstrip("/"), quote(settings.ntfy_reply_topic))
            )
        # Tapping a notification opens the Live page (when the web page is on).
        click_url = ""
        if settings.web_password.get_secret_value() and settings.web_public_url:
            click_url = f"{settings.web_public_url.rstrip('/')}/live/"
        backends.append(
            NtfyBackend(
                settings.ntfy_url,
                settings.ntfy_topic,
                settings.ntfy_token.get_secret_value(),
                reply_url=reply_url,
                click_url=click_url,
            )
        )
    if not backends:
        log.warning(
            "no notification backend configured (set NTFY_URL, or WEB_PASSWORD for the app's "
            "notifications); nobody will be notified"
        )
    return backends


def start_web_push(settings: Settings):
    """The app's notifications (webpush.py), when the web page is on: the phones turn them
    on from it."""
    if not settings.web_password.get_secret_value():
        return None
    try:
        from gatekeeper.webpush import WebPush

        return WebPush(settings.log_dir)
    except ImportError:
        log.warning("the app's notifications need the cryptography package; they're off")
        return None


def web_hosts(settings: Settings):
    """The names the web page answers to (web.Hosts): its own, from the settings, and as
    a Home Assistant add-on (the Supervisor gives every add-on SUPERVISOR_TOKEN), anything
    through Home Assistant's ingress."""
    from urllib.parse import urlsplit

    from gatekeeper import web

    return web.Hosts(
        [
            *settings.web_tls_names.split(","),
            urlsplit(settings.web_public_url).hostname or "",
            *settings.web_hosts.split(","),
        ],
        ingress=bool(os.environ.get("SUPERVISOR_TOKEN")),
    )


def start_hub_name(settings: Settings, tls, hosts=None):
    """The hub's own name and its Let's Encrypt certificate (hubname.py), with a claim code
    (HUB_NAME_CLAIM). The certificate is served next to the self-signed one, on ``tls``,
    and the web page answers to the name from then on (``hosts``, web.Hosts)."""
    claim = settings.hub_name_claim.get_secret_value().strip()
    if not claim:
        return None
    if tls is None:
        log.warning("hub name: it needs the web page over HTTPS (WEB_TLS=1); it's off")
        return None
    from gatekeeper.hubname import HubName, home_address
    from gatekeeper.tls import NamedCertificate

    address = settings.hub_name_address or home_address(settings.web_tls_names.split(","))
    if not home_address([address]):
        log.error(
            "hub name: it points at an address on the home network; set HUB_NAME_ADDRESS "
            "(it's off)"
        )
        return None
    named = NamedCertificate(tls)

    def use(cert_file, key_file, name: str) -> None:
        named.use(cert_file, key_file, name)
        if hosts is not None:
            hosts.add(name)

    return HubName(
        settings.log_dir / "hub-name",
        claim,
        address,
        use,
        api=settings.hub_name_api,
        acme=settings.hub_name_acme,
    ).start()


def start_tunnel(settings: Settings, hub_name, server):
    """The web page away from home through Gatekeeper's relay, with Cloud Plus (tunnel.py).
    It needs the hub's own name (``hub_name``, hubname.HubName) and a password fit to face
    the internet; ``server``: the web page's, which takes the phones' connections."""
    if hub_name is None or not settings.relay:
        return None
    try:
        from gatekeeper.tunnel import MIN_PASSWORD, Tunnel, strong
    except ImportError as e:
        log.warning("relay: off: %s (the remote extra isn't installed)", e)
        return None
    if not strong(settings.web_password.get_secret_value()):
        log.warning(
            "relay: off: the web page's password is shorter than %d characters, and through "
            "the relay the page faces the internet (README, Away from home)",
            MIN_PASSWORD,
        )
        return None
    return Tunnel(hub_name.service, server.process_request).start()


def start_thread(name: str, target, *args, **kwargs) -> None:
    threading.Thread(target=target, args=args, kwargs=kwargs, name=name, daemon=True).start()


def start_packages(
    settings: Settings,
    perception: Perception,
    tracker,
    notifier,
    interaction,
    publisher,
    zones: Zones | None = None,
) -> None:
    """Package alerts: check the doorstep after each visit (packages.py)."""
    zone = (zones or perception).zone(settings.package_zone)
    model = PackageModel()

    def on_change(kind, package, after, came) -> None:
        visit = Visit(
            f"package-{package.since:.3f}",
            settings.camera_name,
            outcome=f"package_{kind}",
            trigger="package",
        )
        visit.details = {"box": list(package.box), "score": package.score, "since": package.since}
        if kind == "picked_up" and settings.threat_levels != "off":
            # Who was at the door: a minute's slack for when they were first seen.
            taken = threat.package_taken(interaction.visits_since(came - 60))
            if taken:
                visit.details["threat"] = {**taken, "acted": settings.threat_levels == "on"}
                log.info("package taken by a visitor (%s)", taken["visitor"])
        # Delivered: the doorstep with the package. Picked up: who came for it.
        image = after.jpeg
        if kind == "picked_up":
            image = perception.person_snapshot(came) or image
        path = settings.snapshot_dir / f"{visit.event_id}-{kind}.jpg"
        path.write_bytes(image)
        visit.image = path
        notifier(visit)
        interaction.log_only(visit)
        publisher.package(bool(watcher.packages))
        if kind == "delivered":
            tracker.delivered(visit.event_id)  # the courier may bring more
        elif kind == "picked_up":
            tracker.picked_up()

    watcher = PackageWatcher(
        present=tracker.person_present,
        frame=perception.latest_frame,
        zone=lambda: zone.polygon,
        score=model.score,
        on_change=on_change,
        state_file=settings.package_state_file,
        baselines=Baselines(settings.package_baseline_dir),
    )
    publisher.package(bool(watcher.packages))
    start_thread("packages", watcher.run_forever)


def start_faces(settings: Settings, tracker, tap):
    """Face recognition (face_watch.py) on the video tap, on its own thread. The models
    download on first use. Returns the watcher."""
    from gatekeeper import faces
    from gatekeeper.face_watch import FaceWatcher

    watcher = FaceWatcher(
        tap,
        detector=None,
        embedder=None,
        gallery=faces.Gallery(settings.gallery_file),
        people=tracker.people,
        on_face=lambda seen: tracker.face_seen(seen.event_id, seen.name),
        threshold=settings.face_match_threshold,
        min_width=settings.face_min_width,
        candidate_dir=settings.candidate_dir,
        candidate_days=settings.face_candidate_days,
    )

    def run() -> None:
        delay = 10.0
        while True:
            try:
                watcher.set_models(
                    faces.Detector(
                        faces.fetch_model(faces.DETECTOR_MODEL, settings.face_model_dir)
                    ),
                    faces.Embedder(
                        faces.fetch_model(faces.EMBEDDER_MODEL, settings.face_model_dir)
                    ),
                )
                break
            except Exception as e:
                log.warning("face recognition models not ready (%s); retrying in %.0f s", e, delay)
                time.sleep(delay)
                delay = min(delay * 2, 600.0)
        log.info("face recognition on: %d people enrolled", len(watcher.gallery.names))
        watcher.run_forever()

    start_thread("face-watch", run)
    return watcher


def start_delivery_guess(settings: Settings, perception):
    """Gatekeeper's guess at each greeted visitor, in shadow (visitor_type.py): from the
    person's path and full-resolution frames of the recording (``perception``'s:
    FrigatePerception's, or with PERCEPTION=own, Gatekeeper's own recordings), YOLOX
    to find them, and a package left in the visit (the visit log). YOLOX and SigLIP load
    when the first guess needs them."""
    from gatekeeper import own_perception as own
    from gatekeeper.visitor_type import DeliveryGuesser, Guesses
    from gatekeeper.visits import read_visits, started

    class Detector:
        _yolox = None

        def _load(self):
            if self._yolox is None:
                model = own.fetch_model(own.YOLOX_TINY, settings.model_dir)
                self._yolox = own.Yolox(model, 0.3, 1, settings.own_perception_device)
            return self._yolox

        def fit(self, width: int, height: int) -> tuple[int, int]:
            return self._load().fit(width, height)

        def detect(self, bgr):
            return self._load().detect(bgr)

    def package_left(event_id: str) -> bool:
        start = started({"event_id": event_id})
        return any(
            r.get("outcome") == "package_delivered"
            and abs(float((r.get("details") or {}).get("since") or 0) - start) <= 120
            for r in read_visits(settings.event_log_file, start - 60)
        )

    log.info("delivery guess on (shadow)")
    return DeliveryGuesser(
        Guesses(settings.visit_guesses_file),
        path=perception.event_path,
        frame=perception.recording_frame,
        detect=Detector(),
        package_left=package_left,
    )


def start_conversation_model(settings: Settings, perception):
    """The conversation model in shadow (conversation_model.py): asked about each visit
    once it's logged, at CONVERSATION_MODEL_URL. With its vision file, about the visit's
    picture too."""
    from gatekeeper.conversation_model import PICTURE_HEIGHT, Answers, Shadow

    def picture(event_id: str) -> bytes | None:
        """The visit's picture, as on the Visits page: a press before anyone was seen has
        the frame its notification sent; a knock has none."""
        if event_id.startswith("press-"):
            path = settings.snapshot_dir / f"{event_id}.jpg"
            return path.read_bytes() if path.is_file() else None
        if event_id.startswith("knock-"):
            return None
        return perception.event_snapshot(event_id, PICTURE_HEIGHT)

    log.info(
        "conversation model on (shadow), at %s%s",
        settings.conversation_model_url,
        ", with the camera" if settings.conversation_model_mmproj else "",
    )
    return Shadow(
        Answers(settings.conversation_model_file),
        settings.conversation_model_url,
        settings.lines,
        treats=settings.halloween_treats,
        picture=picture if settings.conversation_model_mmproj else None,
    )


def knock_log(settings: Settings):
    """The knocks heard, for the Visits page, when the listener is on."""
    if settings.knock_listener == "off":
        return None
    from gatekeeper.knock import Knocks

    return Knocks(settings.knocks_file)


def start_knock_listener(settings: Settings, tap, tracker, on_press=lambda trigger: None):
    """Hearing knocks (knock.py): each one logged, with whether anyone was on camera and
    whether a visit was running. With KNOCK_LISTENER=on, a knock while no visit is running
    is a doorbell press (``on_press("knock")``): someone knocked, maybe out of view. The
    classifier loads with the first check."""
    from gatekeeper.knock import Classifier, KnockListener, Knocks

    knocks = Knocks(settings.knocks_file)

    def on_knock(score: float, at: float) -> None:
        record = {
            "at": round(at, 3),
            "score": round(score, 3),
            "on_camera": tracker.person_present(),
            "in_visit": tracker.in_visit(),
        }
        knocks.add(record)
        log.info(
            "knock heard at the door (%.2f)%s%s",
            score,
            "" if record["on_camera"] else ", nobody on camera",
            ", during a visit" if record["in_visit"] else "",
        )
        if settings.knock_listener == "on" and not record["in_visit"]:
            on_press("knock")

    listener = KnockListener(
        tap,
        lambda: Classifier(settings.own_perception_device),
        threshold=settings.knock_threshold,
        on_knock=on_knock,
    )
    start_thread("knock", listener.run_forever)
    log.info(
        "knock listener on (%s)",
        "a knock is a doorbell press" if settings.knock_listener == "on" else "shadow",
    )


def stop_on_sigterm(
    on_stop: list[Callable[[], None]], exit_fn: Callable[[int], None] = os._exit
) -> None:
    """A clean stop when Docker (or the Home Assistant Supervisor) stops the container.
    As PID 1, Python ignores SIGTERM unless it handles it: Docker then waited 10 s and
    killed it, losing whatever was in progress. Each of ``on_stop`` runs, then it exits."""

    def stop(signum, frame) -> None:
        log.info("Gatekeeper stopping (%s)", signal.Signals(signum).name)
        for fn in on_stop:
            try:
                fn()
            except Exception:
                log.exception("couldn't stop cleanly")
        exit_fn(0)

    signal.signal(signal.SIGTERM, stop)


def used_zones(settings: Settings) -> dict[str, str]:
    """The zones Gatekeeper uses, by name, with what each is for (the Zones page)."""
    purposes: dict[str, str] = {}
    for name in settings.trigger_zone_list:
        purposes.setdefault(name, "visitors here are greeted")
    if settings.door_zone:
        purposes.setdefault(
            settings.door_zone, "the front door: someone appearing here is the household"
        )
    if settings.package_zone:
        purposes.setdefault(settings.package_zone, "the doorstep, checked for packages")
    return purposes


def start_camera_watch(settings: Settings, own, backends):
    """Tell the owner when own perception has had no frame for CAMERA_DOWN_ALERT_MINUTES
    (camera_watch.py). Returns the CameraWatch."""
    from gatekeeper.camera_watch import CameraWatch

    def last_frame() -> float | None:
        newest = own.newest()
        return newest[0] if newest else None

    watch = CameraWatch(
        last_frame,
        backends,
        settings.camera_down_alert_minutes * 60,
        camera=settings.camera_name,
    )
    start_thread("camera-watch", watch.run_forever)
    return watch


def start_own_perception(settings: Settings, zones: Zones, listeners=(), on_look=lambda: None):
    """Our own perception (own_perception.py): it logs each person track, with the zones
    it walked through, and tells each of ``listeners`` (the recorder, and with
    PERCEPTION=own the visits) about its person events and tracks that ended. The zones
    are those Gatekeeper uses (zones.py: drawn on the Zones page, else Frigate's). The
    model downloads on first use. Returns the OwnPerception."""
    from gatekeeper import own_perception as own

    shapes = {name: zones.zone(name) for name in used_zones(settings)}
    tracker = own.Tracker(
        settings.camera_name, lambda: {name: zone.polygon for name, zone in shapes.items()}
    )

    def on_event(event) -> None:
        for listener in listeners:
            listener.on_event(event)

    def on_track(track) -> None:
        log.info(own.summary(track))
        for listener in listeners:
            listener.on_track(track)

    service = own.OwnPerception(
        settings.own_perception_url,
        None,
        tracker,
        fps=settings.own_perception_fps,
        on_event=on_event,
        on_track=on_track,
        on_look=on_look,
    )

    def run() -> None:
        delay = 10.0
        while True:
            try:
                service.detector = own.Yolox(
                    own.fetch_model(own.YOLOX_TINY, settings.model_dir),
                    settings.own_perception_threshold,
                    settings.own_perception_threads,
                    settings.own_perception_device,
                )
                break
            except Exception as e:
                log.warning("own perception model not ready (%s); retrying in %.0f s", e, delay)
                time.sleep(delay)
                delay = min(delay * 2, 600.0)
        log.info(
            "own perception on (%s): %s, zones %s, detector on %s",
            "visits" if settings.perception == "own" else "shadow",
            settings.own_perception_url.split("@")[-1],
            ", ".join(shapes) or "none",
            service.detector.device,
        )
        service.start(start_thread)

    start_thread("own-perception-start", run)
    return service


def main() -> None:
    settings = load_settings()
    setup_logging(settings.log_level, settings.log_format)
    log.info(
        "Gatekeeper %s starting: camera=%s zones=%s mqtt=%s:%s go2rtc=%s",
        __version__,
        settings.camera_name,
        settings.trigger_zones or "any",
        settings.mqtt_host,
        settings.mqtt_port,
        settings.go2rtc_api,
    )
    if saved := saved_settings(settings.log_dir / SAVED_SETTINGS):
        log.info("from the settings page: %s", ", ".join(saved))

    on_stop: list[Callable[[], None]] = []
    stop_on_sigterm(on_stop)
    ensure_dirs(settings)
    health = Health(
        sweep_max_age=max(10 * settings.sweep_interval_seconds, 10.0),
        visit_max_age=settings.visit_timeout_seconds + 30,
    )
    if settings.health_port:
        serve(health, settings.health_port)
    synth = Synthesizer(settings.kokoro_voice)
    # The personality's greetings and no-answer lines: a few of each now, the rest in the
    # background (about 10 s each on a CPU); only lines ready are said.
    lines = {**settings.greeting_texts(), **settings.no_answer_texts(), **settings.goodbye_texts()}
    lines |= settings.halloween_texts()  # only needed one evening a year: in the background
    first_lines = {}
    for kind in ("greeting", "no_answer", "goodbye"):
        mine = [k for k in lines if k == kind or k.startswith(f"{kind}_")]
        pressed = [k for k in mine if k.startswith(f"{kind}_pressed")]
        first_lines |= {
            k: lines[k] for k in [*[k for k in mine if k not in pressed][:3], *pressed[:1]]
        }
    presynth = presynth_all(
        synth,
        settings.out_dir,
        {
            **settings.replies,
            **first_lines,
            **settings.phrases,
            **(settings.threat_texts() if settings.threat_levels != "off" else {}),
            **{
                f"quick_{key}": settings.quick_reply_phrases[key]
                for key in settings.quick_reply_list
            },
        },
    )

    if settings.halloween != "off":
        presynth[occasions.SPOOKY_KEY] = occasions.press_sound(
            settings.halloween_press_sound, settings.out_dir
        )

    later = {k: t for k, t in lines.items() if k not in presynth}
    if later:
        start_thread(
            "presynth-lines", lambda: presynth.update(presynth_all(synth, settings.out_dir, later))
        )

    transcriber = Transcriber(
        settings.whisper_model,
        settings.whisper_compute_type,
        settings.whisper_device,
        settings.whisper_hotwords,
    )
    try:
        transcriber.load()
    except Exception:
        log.exception("could not load the Whisper model; will retry on the first visit")

    # The resident's quick replies from the notification, said by `interaction`
    # (defined below; none can arrive before a visit is notified).
    quick = None
    commands = {}
    if settings.quick_reply_list:
        quick = QuickReplies(
            settings.quick_reply_list,
            settings.quick_reply_window_seconds,
            say=lambda *args: interaction.quick_reply(*args),
        )
        commands[QUICK_REPLY_TOPIC.format(camera=settings.camera_name)] = quick.from_mqtt

    # What sees the door (perception.py): Frigate, or our own perception (PERCEPTION=own,
    # with Frigate, if there is one, only standing in). Its person events go to the
    # tracker (defined below; none arrive before it exists: Frigate's after connect() at
    # the end, own perception's once it has started, below).
    own_visits = settings.perception == "own"
    frigate = None
    if not own_visits or settings.frigate_api:
        frigate = FrigatePerception(
            settings.frigate_api,
            settings.camera_name,
            topic=settings.mqtt_topic,
            subscribe=commands.__setitem__,
        )
    # The zones: drawn on the Zones page, else Frigate's.
    zones = Zones(
        ZoneStore(settings.zones_file, settings.camera_name), frigate.zone if frigate else None
    )
    if own_visits:
        from gatekeeper.own_service import OwnService

        perception = OwnService(zones, settings.clip_dir, fallback=frigate)
        log.info("own perception starts the visits%s", " (Frigate stands in)" if frigate else "")
    else:
        perception = frigate
    perception.start(lambda event: tracker.handle_event(event))
    # The callbacks reference `publisher`, defined below.
    client = build_mqtt_client(
        settings,
        health=health,
        on_connected=lambda: publisher.announce(),
        commands=commands,
    )
    publisher = Publisher(
        client,
        camera=settings.camera_name,
        discovery_prefix=settings.ha_discovery_prefix,
        version=__version__,
        quick_replies=quick.replies if quick else (),
        packages=bool(settings.package_zone),
    )
    publisher.set_will()

    def snapshot(visit) -> bytes | None:
        image = perception.snapshot(visit.event_id)
        if image and visit.event_id.startswith("press-"):
            # A press before anyone was seen has no snapshot of its own: keep the frame
            # sent for the Visits page (snapshots are kept AUDIO_RETENTION_DAYS).
            try:
                (settings.snapshot_dir / f"{visit.event_id}.jpg").write_bytes(image)
            except OSError as e:
                log.warning("couldn't keep the press's picture: %s", e)
        return image

    push = start_web_push(settings)
    notifier = Notifier(
        build_notify_backends(settings, push),
        snapshot=snapshot,
        log_to=EventLog(settings.notification_log_file),
        actions=quick.buttons if quick else lambda visit: [],
        links=(lambda visit: emergency_links(visit, settings.home_address))
        if settings.emergency_buttons
        else (lambda visit: []),
    )
    if quick and settings.ntfy_url:
        replies = NtfyReplies(
            settings.ntfy_url,
            settings.ntfy_reply_topic,
            settings.ntfy_token.get_secret_value(),
            quick.from_button,
        )
        start_thread("quick-replies", replies.run_forever)
    tap = None
    if settings.audio_tap:
        # Reads the camera's audio from now on, so visits listen without connecting.
        tap = AudioTap(settings.audio_rtsp_url)
        health.tap_ok = tap.healthy
        start_thread("audio-tap", tap.run_forever)
    guesser = start_delivery_guess(settings, perception) if settings.delivery_guess else None
    shadow = (
        start_conversation_model(settings, perception)
        if settings.conversation_model == "shadow"
        else None
    )
    interaction = Interaction(
        settings,
        synth=synth,
        transcriber=transcriber,
        presynth=presynth,
        event_log=EventLog(settings.event_log_file),
        tap=tap,
        # Before asking an officer to leave a second time: are they still there?
        present=lambda: tracker.person_present(),
        # A send-off, not the no-answer line, for someone already walking away.
        leaving=lambda: tracker.walking_away(),
        # quick.notified first: a reply's window starts with the notification.
        on_notify=[quick.notified, notifier] if quick else [notifier],
        on_logged=[
            publisher.visit,
            *([guesser.visit_logged] if guesser else []),
            *([shadow.visit_logged] if shadow else []),
        ],
    )

    watcher = None  # face recognition, once the tracker exists

    def run_visit(event_id: str, trigger: str) -> None:
        health.visit_started()
        publisher.conversation(True)
        try:
            visit = interaction.run(event_id, trigger)
            if visit.classification == "likely_delivery":
                tracker.delivered(event_id)  # they may bring more
            if watcher and visit.outcome in HOUSEHOLD_OUTCOMES:
                watcher.keep(event_id, visit.outcome)  # their faces, for enrollment
        finally:
            publisher.conversation(False)
            health.visit_finished()

    def on_not_greeted(event_id: str, outcome: str) -> None:
        interaction.log_not_greeted(event_id, outcome)
        if watcher and outcome == "returned":
            watcher.keep(event_id, outcome)  # back soon after leaving: the household

    def on_household(event_id: str, name: str) -> None:
        interaction.log_household(event_id, name)
        if watcher:
            watcher.keep(event_id, "household")

    # Someone appearing at the door is the household coming out (SessionTracker).
    door = zones.zone(settings.door_zone) if settings.door_zone else None
    tracker = SessionTracker(
        camera=settings.camera_name,
        dwell_seconds=settings.dwell_seconds,
        ttl_seconds=settings.session_ttl_seconds,
        cooldown_seconds=settings.cooldown_seconds,
        trigger_zones=settings.trigger_zone_list,
        door=door.contains if door else None,
        leaving_watch_seconds=settings.leaving_watch_seconds,
        leaving_cooldown_seconds=settings.leaving_cooldown_seconds,
        return_window_seconds=settings.return_window_seconds,
        came_out_quiet_seconds=settings.came_out_quiet_seconds,
        delivery_trip_seconds=settings.delivery_trip_seconds,
        on_not_greeted=on_not_greeted,
        on_went_inside=interaction.went_inside,
        face_min_matches=settings.face_min_matches,
        on_household=on_household,
        on_recognized=interaction.recognized,
        run_visit=run_visit,
    )
    # The high-resolution stream, kept a few seconds back, for faces and recordings.
    video = None
    if settings.face_recognition or settings.recording:
        from gatekeeper.video_tap import VideoTap

        video = VideoTap(settings.face_rtsp_url)
        start_thread("video-tap", video.run_forever)
    if settings.face_recognition:
        watcher = start_faces(settings, tracker, video)
    if settings.web_password.get_secret_value():
        from gatekeeper import web

        page = web.FacesPage(
            settings.face_dir,
            enabled=settings.face_recognition,
            candidate_days=settings.face_candidate_days,
            capture=watcher.capture if watcher else None,
            capturing=watcher.capturing if watcher else None,
        )
        from gatekeeper.visits import Labels, VisitsPage

        visits = VisitsPage(
            settings.event_log_file,
            Labels(settings.visit_labels_file),
            snapshot=perception.event_snapshot,
            snapshot_dir=settings.snapshot_dir,
            guesses=guesser.guesses if guesser else None,
            answers=shadow.answers if shadow else None,
            knocks=knock_log(settings),
            clips=Clips(settings.clip_dir) if settings.recording else None,
        )
        zones_page = ZonesPage(
            zones, used_zones(settings), lambda: (shot := perception.latest_frame()) and shot.jpeg
        )
        from gatekeeper.live import LivePage
        from gatekeeper.logins import Logins

        tls = None
        if settings.web_tls:
            from gatekeeper.tls import certificate, server_context

            names = [n.strip() for n in settings.web_tls_names.split(",") if n.strip()]
            tls = server_context(*certificate(settings.log_dir / "web-tls", names))
        hosts = web_hosts(settings)
        hub_name = start_hub_name(settings, tls, hosts)
        live = LivePage(
            settings.go2rtc_api,
            settings.live_stream,
            settings.live_hd_stream,
            talk_stream=settings.go2rtc_talk_stream,
            owner=interaction,
            emergency=links_911(
                settings.home_address,
                f"I need help at my door at {settings.home_address}. "
                "My doorbell camera is recording.",
            )
            if settings.emergency_buttons
            else None,
        )
        from gatekeeper.settings_page import SettingsPage

        settings_page = SettingsPage(
            settings,
            restart=lambda: start_thread(
                "restart",
                health.restart_when_idle,
                "to use the settings page's settings",
                lambda: os.kill(os.getpid(), signal.SIGTERM),  # stop_on_sigterm's clean stop
            ),
        )
        from gatekeeper.settings_page import SettingsPage

        settings_page = SettingsPage(
            settings,
            restart=lambda: start_thread(
                "restart",
                health.restart_when_idle,
                "to use the settings page's settings",
                lambda: os.kill(os.getpid(), signal.SIGTERM),  # stop_on_sigterm's clean stop
            ),
        )
        server = web.serve(
            page,
            settings.web_password.get_secret_value(),
            settings.web_port,
            visits,
            zones=zones_page,
            live=live,
            tls=tls,
            logged_in=Logins(settings.log_dir / "web-logins.json"),
            push=push,
            replies=quick.from_button if quick else None,
            settings_page=settings_page,
            hosts=hosts,
        )
        tunnel = start_tunnel(settings, hub_name, server)
        if tunnel is not None and live is not None:
            live.relay = tunnel  # Live away from home through the relay's TURN server
    start_thread(
        "sweep", tracker.sweep_forever, settings.sweep_interval_seconds, on_sweep=health.sweep_done
    )
    if settings.package_zone:
        start_packages(settings, perception, tracker, notifier, interaction, publisher, zones)
    own_on = own_visits or settings.own_perception == "shadow"
    recorder = None
    if settings.recording and not own_on:
        log.warning("RECORDING needs OWN_PERCEPTION (it starts the clips); not recording")
    elif settings.recording:
        from gatekeeper.recording import Recorder

        recorder = Recorder(video, tap, settings.clip_dir, settings.camera_name)
        start_thread("recording", recorder.run_forever)
        log.info("recording clips to %s", settings.clip_dir)
    if own_on:
        listeners = [x for x in (recorder, perception if own_visits else None) if x is not None]
        if own_visits:  # it starts the visits: a stall is an internal hang (health.py)
            health.look_max_age = settings.own_perception_stall_seconds
        own = start_own_perception(
            settings, zones, listeners, on_look=health.looked if own_visits else lambda: None
        )
        if own_visits:
            perception.attach(own)
        on_stop.append(own.stop)
        if settings.camera_down_alert_minutes > 0:
            start_camera_watch(settings, own, notifier.backends)
    if recorder is not None:
        on_stop.append(recorder.stop)  # after own perception: its last tracks go in
    start_thread("retention", Retention(settings).run_forever)

    def on_press(trigger: str = "button") -> None:
        """The doorbell pressed (or, ``trigger`` "knock", a knock heard)."""
        action, visit_id = tracker.press(trigger)
        if action == "merged" and trigger == "button":
            interaction.pressed_during(visit_id)  # its next line knows they rang
        if action == "merged":
            # Not on the doorbell listener's event loop: the reply plays audio.
            start_thread(
                "press-reply",
                interaction.acknowledge_press,
                Visit(
                    f"press-{time.time():.3f}",
                    settings.camera_name,
                    outcome="pressed_during_visit",
                    trigger=trigger,
                ),
            )

    if settings.knock_listener != "off":
        if tap is None:
            log.warning("KNOCK_LISTENER needs the audio tap (AUDIO_TAP); not listening")
        else:
            start_knock_listener(settings, tap, tracker, on_press)

    if settings.reolink_host:
        button = DoorbellButton(
            settings.reolink_host,
            settings.reolink_username,
            settings.reolink_password.get_secret_value(),
            on_press=on_press,
        )
        start_thread("button", button.run_forever)
    if settings.hang_exit_seconds:
        start_thread("watchdog", health.watchdog, settings.hang_exit_seconds)

    while True:
        try:
            client.connect(settings.mqtt_host, settings.mqtt_port, 60)
            break
        except Exception as e:
            log.warning("MQTT connect failed, retrying: %s", e)
            time.sleep(5)

    client.loop_forever()
