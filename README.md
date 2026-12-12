# Gatekeeper

AI-powered doorbell assistant. When Frigate detects a person at your door, Gatekeeper greets them through the camera speaker, listens for their response, classifies their intent, and replies — all processed locally on your hardware.

## How it works

```
Frigate detects person
      │
      ▼
  MQTT event
      │
      ▼
 Gatekeeper  (always listening to the camera's mic via go2rtc: the audio tap)
  ├── WebRTC → go2rtc → camera speaker: plays the greeting (one connection per visit)
  ├── Voice activity detection: waits until the visitor has finished answering
  ├── Whisper STT transcribes the answer
  ├── Classifies intent (delivery / solicitor / service / other / no response)
  └── Plays a contextual reply through the camera speaker
```

## Stack

| Component | Role |
|-----------|------|
| [Frigate](https://frigate.video) | Person detection, publishes MQTT events |
| [go2rtc](https://github.com/AlexxIT/go2rtc) | RTSP proxy, WebRTC talkback to camera speaker |
| [Eclipse Mosquitto](https://mosquitto.org) | MQTT broker |
| [Kokoro TTS](https://github.com/hexgrad/kokoro) | Local text-to-speech |
| [faster-whisper](https://github.com/SYSTRAN/faster-whisper) | Local speech-to-text (Whisper tiny, int8) |
| [aiortc](https://github.com/aiortc/aiortc) | WebRTC for audio talkback |

## Prerequisites

- Docker and Docker Compose
- A camera with RTSP streaming and audio talkback (backchannel) support
- Frigate configured with the camera

## Quick start

```bash
git clone https://github.com/Gatekeeper-HA/Gatekeeper.git
cd Gatekeeper
cp .env.example .env
```

Edit `.env` with your values:

```env
SERVER_IP=192.168.x.x       # LAN IP of the machine running Docker
CAMERA_IP=192.168.x.x       # LAN IP of your camera
CAMERA_USER=admin            # Camera RTSP username
CAMERA_PASS=yourpassword     # Camera RTSP password
MQTT_FRIGATE_PASSWORD=...    # One MQTT password per account: openssl rand -hex 16
MQTT_GATEKEEPER_PASSWORD=...
MQTT_HOMEASSISTANT_PASSWORD=...
DATA_DIR=./data              # Where recordings, audio, logs and caches are stored
TZ=America/Chicago
```

Add the notification credentials (the argument is the password you'll type into the ntfy
phone app):

```bash
scripts/ntfy-auth.sh 'a-password-for-the-phone-app' >> .env
```

Then build and start everything:

```bash
docker compose up -d --build
```

Configs (`frigate/config/config.yml`, `go2rtc/go2rtc.yaml`, `mosquitto/config/`) are read
from the repo. Everything the services write lives under `DATA_DIR`.

### Ports on your network

Only services that require a login are published, on `SERVER_IP`:

| Port | Service | Access |
|------|---------|--------|
| 8971 | Frigate UI and API | HTTPS, Frigate login |
| 1883 | MQTT | Per-account passwords (see [MQTT](#mqtt)) |
| 8090 | ntfy notifications | Gatekeeper token / `phone` user; anyone may post a quick reply (signed, see [Quick replies](#quick-replies)) |
| 8098 | Gatekeeper's web page: [visits](#visits), [household faces](#household-faces), [zones](#zones) and [settings](#settings) | `GATEKEEPER_WEB_PASSWORD` (HTTPS with `WEB_TLS`; off without a password). Without it: the [app's](#the-app) files, a notification's snapshot (at an unguessable address, for 12 hours) and a quick reply (signed) |
| 443 | The same web page at the [hub's name](#hub-name) (optional `docker-compose.hubname.yml`) | As 8098 |
| 8123 | Home Assistant (optional `ha` profile) | Home Assistant login |

Frigate's unauthenticated API (5000) and go2rtc (API/UI, RTSP restream, WebRTC) are used
only inside Docker. Without a login, anyone on the network could watch the doorbell or
talk through its speaker.

## Configuration

Gatekeeper is configured via environment variables, set in `docker-compose.yml` (or the
add-on options in Home Assistant). Unset or empty variables use the default.

| Variable | Default | Description |
|----------|---------|-------------|
| `MQTT_HOST` | `mqtt` | MQTT broker host |
| `MQTT_PORT` | `1883` | MQTT broker port |
| `MQTT_TOPIC` | `frigate/events` | Frigate event topic |
| `MQTT_USERNAME`, `MQTT_PASSWORD` | *(none)* | MQTT login. The compose stack sets `gatekeeper` and `MQTT_GATEKEEPER_PASSWORD` |
| `HA_DISCOVERY_PREFIX` | `homeassistant` | Home Assistant MQTT discovery prefix. Empty disables discovery |
| `NTFY_URL` | *(none)* | ntfy server for notifications; empty disables ntfy. The compose stack runs one (`http://ntfy`) |
| `NTFY_TOPIC` | `doorbell` | ntfy topic |
| `NTFY_TOKEN` | *(none)* | ntfy access token (`NTFY_GATEKEEPER_TOKEN` in the compose stack) |
| `QUICK_REPLIES` | `coming,later,no_thanks` | The [quick reply](#quick-replies) buttons on a notification, in order (at most 3); empty turns them off |
| `QUICK_REPLY_WINDOW_SECONDS` | `300` | A quick reply is only said for a visit notified this recently |
| `QUICK_REPLY_COMING` | *The resident is coming to the door. Please wait a moment.* | Said for *I'm coming* |
| `QUICK_REPLY_LATER` | *The resident can't come to the door right now. Please come back another time.* | Said for *Not now* |
| `QUICK_REPLY_NO_THANKS` | *The resident isn't interested, thank you. Have a good day.* | Said for *No thanks* |
| `NTFY_PUBLIC_URL` | `NTFY_URL` | The ntfy server as your phone reaches it, for the quick reply buttons (the compose stack sets `http://<SERVER_IP>:8090`) |
| `NTFY_REPLY_TOPIC` | `<NTFY_TOPIC>-replies` | The topic the buttons post to and Gatekeeper reads |
| `FRIGATE_API` | `http://frigate:5000` | Frigate API, for the visitor's snapshot in notifications |
| `REOLINK_HOST`, `REOLINK_USERNAME`, `REOLINK_PASSWORD` | *(none)* | Reolink doorbell for button presses (login over HTTPS, push events on port 9000). Empty host disables. The compose stack uses the camera's `.env` values |
| `CAMERA_NAME` | `front_door` | Must match the camera name in your Frigate config |
| `GO2RTC_API` | `http://go2rtc:1984` | go2rtc API endpoint |
| `WEB_TLS` | `false` | The web page over HTTPS with its own self-signed certificate, for [talking back](#live) from the Live page. The compose stack reads it from `.env` |
| `WEB_PUBLIC_URL` | `http(s)://<WEB_TLS_NAMES' first>:<WEB_PORT>/` | The web page's address as your phone reaches it: tapping a notification opens its [Live page](#live). The compose stack's `WEB_TLS_NAMES` (`SERVER_IP`) makes the default |
| `WEB_TLS_NAMES` | | The addresses the page is reached at, comma-separated, named in the certificate. The compose stack sets `SERVER_IP` |
| `WEB_HOSTS` | | More names the page answers to, comma-separated, such as a domain of your own behind a reverse proxy ([The web page](#the-web-page)). The compose stack reads it from `.env` |
| `HUB_NAME_CLAIM` | | A claim code from Gatekeeper: turns on the [hub's own name](#hub-name), with a Let's Encrypt certificate. Needs `WEB_TLS`. The compose stack reads it from `.env` |
| `HUB_NAME_ADDRESS` | the first private IPv4 of `WEB_TLS_NAMES` | The address on the home network the name points at |
| `HUB_NAME_API` | `https://api.gatekeeperhome.net` | The name service ([cloud/](cloud/README.md)); run your own with your own domain |
| `RELAY` | on | With Cloud Plus, the web page away from home through Gatekeeper's relay ([Away from home](#away-from-home)). `RELAY=0` keeps it off |
| `HUB_NAME_ACME` | Let's Encrypt | The ACME directory the certificate comes from. Let's Encrypt's staging directory (`https://acme-staging-v02.api.letsencrypt.org/directory`) for tests: its certificates aren't trusted |
| `LIVE_STREAM`, `LIVE_HD_STREAM` | `<CAMERA_NAME>_live`, `<CAMERA_NAME>_live_hd` | go2rtc's streams for the [Live page](#live): the video as it is, the audio as Opus |
| `GO2RTC_TALK_STREAM` | `front_door_talk` | go2rtc stream name for talkback |
| `AUDIO_RTSP_URL` | `rtsp://go2rtc:8554/<CAMERA_NAME>` | RTSP stream for capturing visitor audio |
| `DWELL_SECONDS` | `1` | Seconds a person must be visible before triggering |
| `TRIGGER_ZONES` | *(none)* | Comma-separated Frigate zones (e.g. `porch`). A person must enter one before Gatekeeper greets them, and the dwell counts from entering it. Empty: anywhere in view. Doorbell presses ignore it |
| `DOOR_ZONE` | *(none)* | A Frigate zone at the front door (e.g. `door`). Someone who appears there is the household coming out. With nobody else on camera then or in the `CAME_OUT_QUIET_SECONDS` before, they aren't greeted however long they stay at the door. They're logged `left` when they walk away, or `stepped_out` when they go back in. If someone else was just there, it could be that person's track picking up again at the door, so they're greeted unless they walk out of the zone within `LEAVING_WATCH_SECONDS`. A doorbell press always greets. Someone greeted who then goes in by the door without saying anything (their track ends there, with nobody else on the porch) is the household coming home: Gatekeeper stops talking and sends a quiet notification, *Someone went inside by the front door* (`outcome: entered`). The compose stack draws one next to the doorbell |
| `CAME_OUT_QUIET_SECONDS` | `30` | Someone who appears in the door zone with nobody else on camera then, or this long before, came out of the house: not greeted, however long they stay at the door |
| `LEAVING_WATCH_SECONDS` | `3` | How long someone who appears in the door zone has to walk out of it. On the rig, 90% of the people leaving did within 2.9 s |
| `LEAVING_COOLDOWN_SECONDS` | `15` | After someone leaves by the door, person events this soon count as them too (Frigate sometimes splits one person's track) |
| `PACKAGE_ZONE` | *(none)* | A Frigate zone where packages are left (e.g. `porch`): [package alerts](#package-alerts). The compose stack sets `porch` |
| `DELIVERY_TRIP_SECONDS` | `180` | A delivery often takes several trips (groceries, a pile of parcels). Once one was seen (a package left at the door, or a visitor who said they're delivering), people walking up this soon after it, or after the last trip, are the courier again: not greeted, logged as `delivery_trip`. It's short and ends when the package is picked up, because thieves follow couriers; whoever takes the package is in the *Package picked up* alert. The door rules come first, and a doorbell press still greets. `0` turns it off |
| `RETURN_WINDOW_SECONDS` | `120` | Someone who walks up this soon after someone left by the door is most likely them coming back in (from the car or the mailbox): not greeted or notified, logged as `returned`. A doorbell press still greets. `0` turns it off. The compose stack sets `240`: on the rig, the household's quick returns took up to 3 minutes |
| `FACE_RECOGNITION` | `false` | Recognize the household by face: [household faces](#household-faces). Off by default (biometric data); the compose stack reads it from `.env` |
| `FACE_MATCH_THRESHOLD` | `0.5` | Cosine similarity (0–1) to an enrolled face that counts as a match. On the rig, different people in the household never scored above 0.45 |
| `FACE_MIN_MATCHES` | `2` | Matches to the same person that make someone them |
| `FACE_MIN_WIDTH` | `80` | Faces narrower than this, in pixels of the high-resolution frame, are too small to tell |
| `FACE_RTSP_URL` | `AUDIO_RTSP_URL` | The camera's high-resolution stream (video) |
| `FACE_DIR` | `/faces` | Enrolled faces (`gallery.json`) and faces kept for enrollment (`candidates/`) |
| `PERCEPTION` | `frigate` | What starts the visits: `frigate` (its events over MQTT) or `own`, Gatekeeper's [own perception](#own-perception-starting-the-visits), with Frigate optional. The compose stack reads it from `.env` |
| `OWN_PERCEPTION` | `off` | `shadow`: Gatekeeper also finds and tracks people itself, next to Frigate, and only logs them: [own perception](#own-perception-shadow). The compose stack reads it from `.env` |
| `OWN_PERCEPTION_URL` | `AUDIO_RTSP_URL` + `_sub` | The camera's low-resolution stream (go2rtc's `<CAMERA_NAME>_sub`) |
| `OWN_PERCEPTION_FPS` | `5` | Frames looked at per second, at most. The compose stack sets `3` |
| `OWN_PERCEPTION_THRESHOLD` | `0.3` | The detector's score (0–1) that counts as a person |
| `OWN_PERCEPTION_STALL_SECONDS` | `60` | With `PERCEPTION=own`: own perception not looking for this long makes Gatekeeper unhealthy, and after `HANG_EXIT_SECONDS` it restarts ([health](#health)) |
| `CAMERA_DOWN_ALERT_MINUTES` | `15` | With own perception on: no video from the camera for this long sends the owner one notification (*The … camera is down*), and a quiet one when it's back. Logged as `camera watch: …` warnings. `0` turns it off |
| `OWN_PERCEPTION_THREADS` | `2` | CPU threads for the detector |
| `OWN_PERCEPTION_DEVICE` | `auto` | `auto`: the detector runs on an NVIDIA GPU when the image has CUDA ([GPU](#gpu-nvidia)) and it works, else on the CPU. `cuda` logs a warning when it falls back. The GPU override sets `cuda` |
| `RECORDING` | `false` | Gatekeeper's own clips while someone's at the door, from `FACE_RTSP_URL` and the microphone: [recordings](#recordings). Needs `OWN_PERCEPTION`; the compose stack reads it from `.env` |
| `CLIP_DIR` | `/clips` | Where the clips are kept, a folder a day |
| `CLIP_RETENTION_DAYS` | `7` | Days clips are kept (0 = forever) |
| `DELIVERY_GUESS` | `false` | Gatekeeper's guess at each greeted visitor, a delivery or not: [delivery guess](#delivery-guess-shadow). Shadow only; the compose stack reads it from `.env` |
| `CONVERSATION_MODEL` | `off` | `shadow`: after each visit, the conversation model is asked what it would have said, for the Visits page and the daily report: [conversation model](#conversation-model-shadow). The compose stack reads it from `.env`, with `CONVERSATION_MODEL_FILE` for the `conversation-model` service |
| `CONVERSATION_MODEL_URL` | `http://conversation-model:8080` | Where the conversation model's llama.cpp server listens |
| `CONVERSATION_MODEL_MMPROJ` | *(empty)* | The conversation model's vision file (a `.gguf` beside the model; the compose stack gives it to the `conversation-model` service too). Set, the model is also asked what it sees in each visit's picture: [conversation model](#conversation-model-shadow) |
| `KNOCK_LISTENER` | `off` | `shadow`: Gatekeeper listens for knocks at the door and logs them; `on`: a knock is also a doorbell press: [knocks](#knocks). Needs the audio tap and an NVIDIA GPU to be quick. The compose stack reads it from `.env` |
| `KNOCK_THRESHOLD` | `0.5` | The sound classifier's *Knock* score (0–1) that counts as a knock |
| `MODEL_DIR` | `~/.cache/gatekeeper/models` | Where the detector's model is downloaded (once) |
| `WEB_PORT` | `8098` | The web page: [visits](#visits), [household faces](#household-faces) and [zones](#zones) |
| `WEB_PASSWORD` | *(none)* | Its password, asked for on its login page (scripts can send it with HTTP Basic, any user name). Without one the page is off. The compose stack reads `GATEKEEPER_WEB_PASSWORD` from `.env` |
| `FACE_CANDIDATE_DAYS` | `14` | How long the faces of people who went in by the door are kept for you to enroll |
| `LISTEN_SECONDS` | `4` | How long to wait for the visitor to start answering after the greeting (or, without the audio tap, how long to record after it) |
| `AUDIO_TAP` | `true` | Read the camera's audio all the time and stop listening when the visitor stops talking. `false`: record a fixed window per prompt |
| `VAD_THRESHOLD` | `0.5` | Speech probability (0–1) above which audio counts as the visitor talking |
| `END_SILENCE_MS` | `800` | Silence after the visitor's last word that ends their answer. If they start again while it's being transcribed, Gatekeeper listens on |
| `MAX_ANSWER_SECONDS` | `15` | Cut off an answer longer than this |
| `TALKBACK_SESSION` | `visit` | `visit`: one talkback connection per visit. `clip`: a new one per phrase (slower; for cameras that misbehave with a long connection) |
| `SESSION_TTL_SECONDS` | `120` | Forget a Frigate event this long after its last update |
| `SWEEP_INTERVAL_SECONDS` | `1` | How often sessions are checked for dwell and expiry |
| `COOLDOWN_SECONDS` | `90` | After a visit, new person events this soon are merged into it instead of greeting again |
| `VISIT_TIMEOUT_SECONDS` | `180` | Give up on a visit (greet, listen, reply; a whole conversation) after this long |
| `LEAVE_CHECK_SECONDS` | `20` | After asking an officer without a judge-signed warrant to leave, wait this long; if Frigate still sees someone on the porch, ask again more firmly |
| `WHISPER_MODEL` | `tiny` | Whisper model (`tiny`, `base.en`, `small.en`, ...). On a 4-core CPU, `base.en` takes ~3.4 s per visit vs ~1.8 s for `tiny`, but hears noticeably better; the compose stack uses `base.en` |
| `WHISPER_DEVICE` | `auto` | `auto` runs Whisper on an NVIDIA GPU when there is one (see [GPU](#gpu-nvidia)), else on the CPU; or `cpu`, `cuda` |
| `WHISPER_COMPUTE_TYPE` | `auto` | `auto` is `int8` on the CPU and `int8_float16` on a GPU; or any CTranslate2 type (`float32` if issues arise) |
| `WHISPER_HOTWORDS` | *(none)* | Comma-separated words and names Whisper should expect, e.g. local candidates' names |
| `KOKORO_VOICE` | `af_heart` | TTS voice (see voices below) |
| `GREETING` | *(none)* | What Gatekeeper says when a visitor is detected, if you want only one greeting. Without it, Gatekeeper's [personality](#personality) picks one of `GREETING_LINES`. Keep saying the property is monitored |
| `GREETING_LINES` | 11 greetings (`config.py`) | The greetings, one at random, never the same twice in a row; each says the property is monitored. A JSON list replaces them |
| `GREETING_PRESSED_LINES` | 2 greetings | Said too after a doorbell press: they answer the bell |
| `REPLY_DELIVERY` | *Thank you. Please leave the package at the door.* | Reply to a delivery |
| `REPLY_SALES` | *No solicitation. Please leave the property.* | Reply to a solicitor |
| `REPLY_MAINTENANCE` | *Please wait while I notify the resident.* | Reply to a service visit |
| `REPLY_GENERIC` | *Thank you. Please wait while I notify the resident.* | Reply to any other answer |
| `REPLY_NO_ANSWER` | *(none)* | Reply to silence or a one-word answer, if you want only one line. Without it, Gatekeeper's [personality](#personality) picks one of `NO_ANSWER_LINES` |
| `NO_ANSWER_LINES` | 20 lines (`config.py`) | What Gatekeeper says when someone doesn't answer the greeting, one at random, never the same twice in a row. A JSON list replaces them |
| `NO_ANSWER_PRESSED_LINES` | 2 lines | Said too after a doorbell press: they mention the bell |
| `GOODBYE_LINES` | 7 send-offs | Said instead of a no-answer line to someone already walking away when the greeting gets no answer (a courier who dropped something off, mostly). A JSON list replaces them; `REPLY_GOODBYE` sets a single one |
| `REPLY_PRESSED` | *The resident has already been notified.* | Said when the doorbell is pressed during a visit's cooldown |
| `THREAT_LEVELS` | `off` | [Threat levels](#threat-levels): `shadow` assesses each visit and logs it (nothing else changes); `on` also acts on it. The compose stack reads it from `.env`; [Settings](#settings) can set it |
| `THREAT_LINES` | 4 lines (`config.py`) | What Gatekeeper says to a suspicious visitor (level 2), one after another while they stay: that the resident knows and it's recorded, the big dog behind the door, that the police will be called, a last warning. A JSON list replaces them |
| `PHRASE_THREAT_URGENT` | *You need to leave now. The resident has been alerted, and you are being recorded.* | The first line to a threat (level 3), then the rest of `THREAT_LINES` |
| `EMERGENCY_BUTTONS` | `false` | Opt-in: *Text 911* and *Call 911* buttons on the notification of a suspicious visitor or an emergency. *Text 911* opens your phone's messages to 911 with `HOME_ADDRESS` and what happened filled in; you still tap send. The compose stack reads both from `.env`; [Settings](#settings) can set them |
| `HOME_ADDRESS` | *(none)* | Your street address, for *Text 911*. Without it, only *Call 911* |
| `HALLOWEEN` | `auto` | [Halloween](#halloween): `auto` is October 31 from `HALLOWEEN_START_HOUR` (`16`) to `HALLOWEEN_END_HOUR` (`22`), local time; `on` or `off` force it. The compose stack reads it from `.env`; [Settings](#settings) can set it |
| `HALLOWEEN_PRESS_SOUND` | `witch` | The sound a doorbell press or a knock plays before the Halloween greeting: `witch` (a cackle), `theremin`, or the path to your own sound file in any format, e.g. `/audio/my-laugh.mp3` (the first 10 s are played). The compose stack reads it from `.env`; [Settings](#settings) can set it |
| `HALLOWEEN_TREATS` | `unset` | The answer to "trick or treat": `bowl` (help yourselves from the bowl by the door), `none` (no treats this year), or `unset` (compliments the costumes and promises nothing). The compose stack reads it from `.env`; [Settings](#settings) can set it |
| `HALLOWEEN_GREETING_LINES`, `HALLOWEEN_NO_ANSWER_LINES`, `HALLOWEEN_GOODBYE_LINES`, `HALLOWEEN_REPLY_LINES` | 5, 4, 3 and 3 lines | Halloween's own lines, each a JSON list; `HALLOWEEN_REPLY_LINES` replaces the ones `HALLOWEEN_TREATS` picks |
| `PHRASE_EMERGENCY_WAIT` | *I have alerted the resident. Please wait.* | To someone reporting an emergency |
| `PHRASE_POLICE_ASK_REASON` | *This is an automated assistant, and this conversation is recorded. What is the reason for your visit, and do you have a warrant?* | First question to law enforcement, unless their first sentence already said why they came or whether they have a warrant |
| `PHRASE_POLICE_DISCLOSURE` | *This is an automated assistant, and this conversation is recorded.* | Said instead, right before the next question, when the reason question is skipped |
| `PHRASE_POLICE_ASK_WARRANT` | *Do you have a warrant? Please answer yes or no.* | If they haven't said |
| `PHRASE_POLICE_ASK_IDENTITY` | *Please state your agency, your name, and your badge number.* | |
| `PHRASE_POLICE_SHOW_WARRANT` | *Please hold the warrant close to the camera and keep it still. Is it signed by a judge?* | Six photos are taken while they answer; the sharpest goes with the notification |
| `PHRASE_POLICE_HOLD_WARRANT` | *Please keep holding it there while I look it over. I'll let you know when I'm finished.* | If they answer before the photos are all taken |
| `PHRASE_POLICE_WARRANT_DONE` | *I'm finished. You can lower it now.* | Once they are |
| `PHRASE_POLICE_NOTIFYING` | *Thank you. I am notifying the resident now. Please wait.* | After a judge-signed warrant and their ID |
| `PHRASE_POLICE_LEAVE` | *The resident does not consent to entry or a search without a warrant signed by a judge. Please leave the property.* | Otherwise |
| `PHRASE_POLICE_LEAVE_AGAIN` | *You have been asked to leave. The resident does not consent to your presence, this conversation is recorded, and legal action will be taken if you remain.* | If they're still there `LEAVE_CHECK_SECONDS` later |
| `PHRASE_CIVIC_ASK_IDENTITY` | *Thanks for stopping by. Could you tell me your name, and who you're with?* | First question to a candidate or canvasser |
| `PHRASE_CIVIC_ASK_MESSAGE` | *What message would you like me to pass on to the resident?* | |
| `PHRASE_CIVIC_THANKS` | *Thank you. I'll make sure the resident gets your message. Feel free to leave any literature at the door.* | |
| `AUDIO_DIR` | `/audio` | Visitor clips (`in/`) and synthesized speech (`out/`) |
| `LOG_DIR` | `/logs` | Directory for `events.jsonl` |
| `AUDIO_RETENTION_DAYS` | `7` | Delete visitor recordings (and per-visit synthesized speech) older than this. `0` keeps them forever |
| `EVENT_LOG_RETENTION_DAYS` | `30` | Delete rotated daily visit logs older than this. `0` keeps them forever |
| `HEALTH_PORT` | `8099` | Port for `GET /healthz` (200 when healthy, 503 otherwise, with details as JSON). `0` disables it |
| `HANG_EXIT_SECONDS` | `300` | Exit (so Docker restarts Gatekeeper) when the session loop has stalled, a visit is stuck, or (with `PERCEPTION=own`) own perception has stalled for this long. `0` disables it. The compose stack reads it from `.env` |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `LOG_FORMAT` | `text` | `text`, or `json` for one JSON object per line. Every line carries the visit's Frigate `event_id` |

### Available voices

| Voice | Description |
|-------|-------------|
| `af_heart` | Female, warm (default) |
| `af_bella` | Female, bright |
| `af_sarah` | Female, natural |
| `am_michael` | Male, neutral |
| `am_adam` | Male, deep |
| `bm_george` | British male |
| `bf_emma` | British female |

## go2rtc setup

Your `go2rtc.yaml` must define a talkback stream with `backchannel=1`:

```yaml
streams:
  front_door: rtsp://${CAMERA_USER}:${CAMERA_PASS}@${CAMERA_IP}:554/h264Preview_01_main#backchannel=0
  front_door_talk: rtsp://${CAMERA_USER}:${CAMERA_PASS}@${CAMERA_IP}:554/h264Preview_01_main#backchannel=1
```

The stream names must match `CAMERA_NAME` and `GO2RTC_TALK_STREAM` in docker-compose.

## GPU (NVIDIA)

With an NVIDIA GPU, `docker-compose.gpu.yml` moves the slow parts onto it.
- **Frigate** detects people with YOLOv9 instead of its small default CPU model, so it makes
  fewer mistakes (a bush at dawn, for example).
- **Whisper** uses a much larger model and transcribes a visitor's answer in a fraction of
  the time `base.en` takes on a CPU, which is most of the wait for a reply. On a GTX 1660 Ti
  with real visits, per answer:
  - `large-v3-turbo`: 1.1 s, and the most accurate (the override's default);
  - `small.en`: 0.5 s;
  - `base.en` on a 4-core CPU: 4.0 s.
- **Our own person detector** ([own perception](#own-perception-shadow)), when it's on: about
  19 ms a frame on a GTX 1660 Ti, against about 265 ms on a 4-core CPU.

The default image stays CPU-only.

1. **Install the NVIDIA driver and the
   [NVIDIA Container Toolkit](https://docs.nvidia.com/datacenter/cloud-native/container-toolkit/latest/install-guide.html)**,
   then run `sudo nvidia-ctk runtime configure --runtime=docker` and restart Docker. Check it
   with `docker run --rm --gpus all ubuntu nvidia-smi`.
2. **Export the detection model once:** `scripts/gpu/export-yolov9.sh` (a few minutes; YOLOv9-s
   at 320×320). It writes it to `${DATA_DIR}/frigate/config/model_cache/`. YOLOv9 is GPL-3.0;
   you export it yourself, and Gatekeeper doesn't ship it.
3. **Turn it on** by adding this to `.env`:
   ```
   COMPOSE_FILE=docker-compose.yml:docker-compose.gpu.yml
   ```
   then run `docker compose up -d --build`. The Gatekeeper image builds with the CUDA
   libraries (`VARIANT=cuda`, about 4 GB more), and Frigate runs its `-tensorrt` image with
   `frigate/config/config.gpu.yml`. That's `config.yml` plus the GPU detector, and a test
   keeps the two in sync, so edit zones and masks in both.
4. **Check it:**
   - Frigate's *System* page lists the `onnx` detector, at about 20 ms per inference on a
     GTX 1660 Ti (its default model takes 80 ms or more on a CPU).
   - Gatekeeper's log says `loading Whisper model: … on cuda (int8_float16)`.
   - If CUDA doesn't work, Whisper falls back to the CPU and logs why.
   - With `OWN_PERCEPTION=shadow`, the log says `own perception on (shadow): … detector on
     cuda`. If it says `cpu`, a warning before it says why.
5. **Optional, GPU video decoding:** Frigate still decodes the camera's video on the CPU. To
   move that to the GPU too, add `hwaccel_args: preset-nvidia` under the camera's `ffmpeg`
   in `config.gpu.yml`. It needs the driver's NVDEC library (`libnvcuvid.so.1`), which
   Ubuntu's headless and server driver packages leave out (install
   `libnvidia-decode-<version>` to add it). Without it, Frigate gets no frames at all: check
   that the camera shows about 5 fps on the *System* page after restarting Frigate.

## Host memory

Frigate records around the clock, and Linux keeps what it writes in memory as cache. With
the default setting, the kernel swaps out what sits idle between visits rather than drop
that cache: Whisper's buffers, own perception and the conversation model's tables. The next
visit then waits while they're read back from disk.
- On the project's rig (6.7 GB of RAM, swap on a spinning disk, the conversation model on),
  3 of its 4 GB of swap were in use.
- The first visit after a long quiet stretch took 5.5 s to transcribe an answer instead of
  1.1–1.5 s, and the conversation model took 73 s for a turn instead of 1–2 s.

On a Docker host you run yourself, tell the kernel to drop cache first:

```
sudo sysctl vm.swappiness=10
echo vm.swappiness=10 | sudo tee /etc/sysctl.d/99-gatekeeper.conf
```

The first line applies it now; the second keeps it after a reboot. It applies to the whole
machine, which is what you want on a box that runs only Gatekeeper and its stack. Swap on an
SSD rather than a spinning disk, and RAM to spare, help too. (Home Assistant OS manages its
own host.)

The daily report shows whether it's working:
- its *Host memory* line gives the memory and swap in use when the report ran;
- the Whisper and conversation model lines say how often the slowest answer waited on the
  disk.

## Personality

Visitors talk to a doorbell that talks like a person, not like an automated announcement.

**The greeting** is one of 11, friendly and a little funny, and every one tells them the
property is monitored, one way or another. For example:

- *"Hi there! You're on camera, and I'm all ears. What brings you by?"*
- *"Welcome! This front door is monitored, and I'm the one doing the monitoring. How can I
  help?"*
- After a doorbell press: *"You rang? This is the doorbell speaking, and this property is
  monitored. What can I do for you?"*

**When someone doesn't answer**, Gatekeeper says one of its no-answer lines:
friendly, funny, and every one still asks why they came, or tells them they can go. For
example:

- *"Hi! Are we having a conversation, or are you just here to admire my front door?"*
- *"Press one to explain why you're here. Press two to leave. Silence will automatically
  select option two."*
- *"Is it a delivery? An emergency? A social visit? Find out after this very uncomfortable
  silence!"*
- After a doorbell press: *"You rang my bell, not my emotional support hotline. What do
  you need?"*

**Someone already walking away** when the greeting gets no answer (a courier who dropped
something off, mostly: on a doorbell camera, leaving is moving back up the frame) gets a
send-off instead, such as *"Leaving so soon? Thanks for stopping by!"*, and Gatekeeper
doesn't wait for an answer.

Each is picked at random, never the same twice in a row. Set your own with
`GREETING_LINES` and `NO_ANSWER_LINES` (JSON lists), or `GREETING` and `REPLY_NO_ANSWER`
for a single line. Greetings take 4-7 s to say, no-answer lines 4-8 s. A few of each are
synthesized at startup and the rest in the background (about 10 s each on a CPU, once;
they're cached). The daily report shows how often each line got the visitor talking.

## Threat levels

With `THREAT_LEVELS=on`, Gatekeeper watches for signs that a visit isn't what it seems. It
never decides that someone is a criminal: it notices signs, raises a level, tells you why,
and stops engaging.

| Sign (from what they say) | Weight |
|---|---|
| Asks whether anyone's home, or when someone will be back | moderate |
| Asks to come in, to use the bathroom, or to open the door | moderate |
| Asks for a door, gate or alarm code, or to turn the alarm off | moderate |
| Sounds like a scam: a final notice, a shut-off, pay now, gift cards, the IRS, a free inspection | moderate |
| Swears | moderate |
| Demands to be let in: *open the damn door*, *I know you're in there* | strong |
| A threat: to break in or kick in the door, to hurt someone, a weapon | urgent |
| Late at night (11 pm to 5 am) | weak: raises the others, never counts alone |

| Level | When | At the door | On your phone |
|---|---|---|---|
| 1, watch | one sign | as usual | the usual notification, with a *Note:* saying what it was |
| 2, suspicious | a strong sign, or two others | stops answering and talks them off the property: `THREAT_LINES` in turn, listening between them, until they leave | *Suspicious visitor*, priority 5, with *Why:* |
| 3, urgent | a threat, or several strong signs | the same, starting with `PHRASE_THREAT_URGENT` | *Urgent: threatening visitor*, priority 5, with *Why:* |

The lines never say anything about the household, and they mention the police only as what
will happen, never that they were called:

1. *"I've let the resident know you're here. This visit is being recorded."*
2. *"Just so you know, there's a very big dog behind this door, and he doesn't like
   strangers."*
3. *"You need to leave the property now. If you don't, the police will be called."*
4. *"This is your last warning. Leave now."*

**A package taken by a visitor.** When a package disappears after a visit where only
visitors came (nobody went in, came out of the door, or was recognized by face), the
*Package picked up* notification becomes *Package taken by a visitor*, priority 5. It
quotes what they said at the door (*"UPS, return pickup"*), so you can tell a return or a
neighbor from a theft. It has no 911 buttons: a package already gone isn't an emergency in
progress.

With `EMERGENCY_BUTTONS` on, the notification of a suspicious visitor or an emergency has
*Text 911* and *Call 911* buttons. *Text 911* opens your phone's messages, addressed to 911,
with your address and what happened written for you, and you still tap send: Gatekeeper never
contacts 911 itself. Text-to-911 isn't available everywhere. Where it isn't, your carrier
replies that you need to call, so *Call 911* is always there too.

Every other notification has no 911 button: they're only for what Gatekeeper judges an
emergency or a suspicious visitor, and then they come first. For anything it didn't catch,
*Call 911* and *Text 911* (with your address) are out of the way at the end of the Live
page, under *More*. Tapping a notification opens that page.

Emergencies and officers keep their own conversations (the levels are recorded, not acted
on). What someone looks like, how they talk or what language they speak never counts.
`THREAT_LEVELS=shadow` assesses every visit and logs it, without changing anything: the
daily report shows each level and sign. This first version reads the visitor's words (English); signs from the
camera (a package taken, a hidden face, faces not allowed at the property) come next.

## Halloween

On Halloween evening (October 31, 4 pm to 10 pm by default: `HALLOWEEN`), the doorbell
plays along:

- **A doorbell press or a knock** plays a short spooky sound outside before the greeting: a
  witch's cackle by default, or a theremin's *"ooo-EEE-ooo"* (`HALLOWEEN_PRESS_SOUND`).
  For your own sound, put the file in the audio folder (`${DATA_DIR}/gatekeeper/audio` on
  the compose stack) and set `HALLOWEEN_PRESS_SOUND=/audio/<file>`. The chime indoors is the
  doorbell's own and doesn't change.
- **The greeting** is a Halloween one, and still says the door is watched or recorded:
  *"Boo! Did I scare you? Happy Halloween! This haunted doorbell sees and records all. What
  do you say?"*
- **A shy trick-or-treater** who doesn't answer gets a gentle nudge instead of the usual
  teasing: *"Too spooked to speak? That's okay! Just say trick or treat, if you dare."*
- **"Trick or treat"** is classified `trick_or_treat`. So are the ways kids say it: "tricker
  treat", "can I have candy?", "treats!", "boo!". So is any other answer to the greeting's
  *"Trick or treat?"* that evening, even "Yes!" or "I'm a dinosaur!", unless it's an
  emergency, an officer, a delivery, a salesperson, a service visit or a canvasser. The
  answer follows `HALLOWEEN_TREATS`: *"Help yourselves to a treat from the bowl, one each. The
  ghosts are counting!"* with `bowl`, a friendly *"no treats this year"* with `none`, and
  only compliments with `unset`. No line says or hints that anyone will come to the door.
- **The notification** is *Trick-or-treaters at the front door*, at normal priority.

Other visitors that evening get the usual replies, and an emergency is still an emergency
(a kid dressed as a police officer is a trick-or-treater, though). Outside the evening,
"trick or treat" means nothing special.

## Visitor classification

Gatekeeper records from the start of the greeting, cuts the greeting's own echo out of the
transcript (if the visitor says nothing, `REPLY_NO_ANSWER` asks again and Gatekeeper listens
once more), and classifies what the visitor said by whole words and phrases (English only).
Categories are checked top to bottom; the first match wins.

| Classification (`events.jsonl`) | Matches, for example | What happens |
|----------------|----------|-------|
| `emergency` | emergency, welfare check, 911, ambulance, fire department, on fire, smoke, gas leak, injured… | A conversation: see [Conversations](#conversations) |
| `law_enforcement` | police, officer, sheriff, deputy, detective, trooper, warrant, FBI, homeland security, immigration… | A conversation |
| `civic` | candidate, campaign, running for, election, vote, register to vote, senator, city council, petition, canvassing, canvasser, political, PAC, DFL, GOP… | A conversation |
| `solicitor` | selling, sales, survey, donations, charity, solar, church… | `REPLY_SALES` |
| `likely_delivery` | delivery, package, parcel, FedEx, UPS, USPS, Amazon, DoorDash, Uber Eats, groceries… | `REPLY_DELIVERY` |
| `service_visit` | repair, maintenance, technician, plumber, electrician, meter, appointment, install… | `REPLY_MAINTENANCE` |
| `trick_or_treat` | trick or treat, candy, treats, boo, Halloween; and any answer not matched below (on [Halloween](#halloween) evening only, right after `emergency`) | A Halloween treat line |
| `cooperative_other` | Any other answer of two or more words | `REPLY_GENERIC` |
| `no_response` | Silence or a single word | `REPLY_NO_ANSWER` |

Solicitors are checked before deliveries, so "I'm selling Amazon gift cards" is a solicitor,
not a delivery. An emergency is checked first of all, so "Police, we're doing a welfare
check" is an emergency.

## Conversations

Some visitors get a short conversation instead of one reply. Every line is a setting
(`PHRASE_*`), and every answer is in the visit log (`dialogue`, plus what was learned in
`details`) and in the notification.

- **Candidates, campaigns and canvassers** (`civic`): Gatekeeper asks who they are and who
  they're with (unless they've just said), then what message they'd like passed on (they can talk for up to 30 s). It
  thanks them, promises to pass it on, and suggests leaving literature at the door. You get
  one notification with their name and message.
- **Emergencies** (`emergency`): you get an urgent notification (ntfy priority 5) at once,
  and the visitor hears "I have alerted the resident. Please wait." Responders are never sent
  away.
- **Law enforcement** (`law_enforcement`):
  1. You get an urgent notification at once, before Gatekeeper says anything more.
  2. Gatekeeper says it's an automated assistant and that the conversation is recorded, then
     asks the reason for the visit and whether they have a warrant. If their first sentence
     already said why they came or whether they have a warrant, it only says the first part
     (`PHRASE_POLICE_DISCLOSURE`). If the warrant is unclear, it asks yes or no. An
     emergency here switches to the emergency conversation.
  3. It asks for their agency, name and badge number.
  4. With a warrant, it asks them to hold it close to the camera and keep it still, and
     whether a judge signed it. It takes 6 full-resolution photos half a second apart from
     the camera's main stream (via go2rtc), keeps them in `audio/snapshots/`, and attaches
     the sharpest to the notification. If they answer before the photos are all taken, it
     asks them to keep holding it and says when it's finished.
  5. **A warrant signed by a judge:** "Thank you. I am notifying the resident now."
  6. **Otherwise:** "The resident does not consent to entry or a search without a warrant
     signed by a judge. Please leave the property." If Frigate still sees someone on the
     porch `LEAVE_CHECK_SECONDS` later, it says `PHRASE_POLICE_LEAVE_AGAIN`.
  7. A final notification says how it ended, with their ID, reason and warrant.

  These lines state the resident's position; they aren't legal advice. Have a lawyer review
  them (and any change you make) for where you live.

`WHISPER_HOTWORDS` helps Whisper with names it would otherwise mishear, such as local
candidates'.

## Doorbell button

With `REOLINK_HOST` set, Gatekeeper listens for presses of a Reolink doorbell's button
(the same push events Home Assistant's Reolink integration uses; no Home Assistant needed):

- A press while someone is waiting out `DWELL_SECONDS` greets them right away.
- A press before Frigate has detected anyone starts a visit anyway, with the camera's latest
  frame as the snapshot.
- A press during a visit or its cooldown sends a *Doorbell pressed* notification and, if the
  speaker isn't mid-visit, says `REPLY_PRESSED`.

Visit records carry `trigger`: `person` (Frigate detection) or `button`.

**When the doorbell restarts.** Reolink doorbells restart for their weekly maintenance
(*Settings → System → Maintenance*, on a weekly schedule) and after a firmware
update (*Auto update*), and their push events stop. Gatekeeper notices when the events
stop and connects again, and the log says so: `doorbell button listener stopped: push
events stopped (did the doorbell restart?)`, then `listening for button presses on …
(firmware …)`. The daily report lists each restart, how long the button wasn't heard, and
the firmware, so an update shows the day it happens. Its `doorbell_button` check fails if
the button isn't being heard when the report runs.

## Notifications

As soon as the visitor's answer is classified (before the reply plays), Gatekeeper sends a
notification with what they said, how it replied, and Frigate's snapshot of them. Visits
where Gatekeeper couldn't talk to the visitor (talkback failed, busy, timed out) are
notified too.

The compose stack runs a private [ntfy](https://ntfy.sh) server on port 8090. Access is
denied by default: only Gatekeeper's token can publish to the `doorbell` topic, and only
the `phone` user can read it. In the ntfy Android app:

1. **+** → *Use another server* → `http://<SERVER_IP>:8090`, topic `doorbell`.
2. Log in as `phone` with the password you gave `scripts/ntfy-auth.sh`.

The phone must be able to reach the server (home Wi-Fi, or a VPN when away).

### In the app

The installed app ([The app](#the-app)) gets the same notifications, without ntfy. Open
the Visits page in the app and tap *Turn on* next to *Notifications on this phone are off*;
*Send a test* checks that they arrive. They go through the phone's own push service
(Google's for Chrome on Android, Apple's on an iPhone), encrypted for that phone, so the push
service can't read them. There's no account to make, and the server only sends: the phone
gets them anywhere, though opening one away from home needs a way in (a VPN, Tailscale).

- Tapping one opens Live. A visit's next notification replaces its earlier one (the full
  story after an officer's first alert).
- The quiet ones (the household coming home) make no sound, as with ntfy.
- The visitor's snapshot shows when the phone can reach the server. A notification can't
  carry a picture, so the phone fetches it from an unguessable address that works without
  logging in, kept in the server's memory for 12 hours (as long as an undelivered
  notification is kept).
- The buttons: as many as the phone shows (Chrome has shown two), 911 first, then the
  [quick replies](#quick-replies). 911 is one button, *Call or text 911*: it opens a page
  with *Call 911* and *Text 911* (`EMERGENCY_BUTTONS`), one tap more than ntfy's. That page
  is built into the app, so it opens even when the phone can't reach the server. A quick
  reply needs the server: if the phone can't reach it, a notification says the reply
  wasn't said.
- On an iPhone, only in the app added to the Home Screen (iOS 16.4 or later).
- The phones are kept in `LOG_DIR/web-push.json`, and the key in `LOG_DIR/web-push-key.pem`.
  A new key ends every phone's subscription: turn them on again.

## Quick replies

A doorbell notification has buttons to answer the visitor without going to the door:
**I'm coming**, **Not now** and **No thanks**. Pressing one makes Gatekeeper say that line
at the door (`QUICK_REPLY_COMING`, `QUICK_REPLY_LATER`, `QUICK_REPLY_NO_THANKS`). If
Gatekeeper is still talking to the visitor, it says it right after.

- **Within 5 minutes** (`QUICK_REPLY_WINDOW_SECONDS`) of the notification. A button pressed
  later does nothing, so an old notification can't talk to whoever is at the door now.
- **Once** per button and visit.
- **Not on the interim alert** while an officer is being questioned; the final
  notification has them.

**How it works with ntfy:** each button posts the visit's id, the reply and a signature to the
`doorbell-replies` topic, and Gatekeeper follows that topic. The phone posts without logging
in, so the compose stack lets anyone post there (and only Gatekeeper read it). The signature
is made with a key Gatekeeper creates at startup, so only buttons from its own notifications
work. After a restart, older buttons stop working. On your own ntfy server, allow anonymous
writes to the reply topic (`ntfy access everyone doorbell-replies write-only`) and give
Gatekeeper's user read access to it.

**In the app** ([notifications in the app](#in-the-app)), each button posts the same signed
text to the web page's `push/reply`, which needs no login for the same reason.

**Home Assistant** gets a *Say: …* button per reply on the Gatekeeper device (see [MQTT](#mqtt)),
which answers the latest visit. Use them in a dashboard, or as actions of your own
actionable notifications.

Each reply is logged in `events.jsonl` as a `quick_reply` record with the visit's id
(see [Visit log](#visit-log)), and the daily report counts them.

## Package alerts

With `PACKAGE_ZONE` set, you get **Package at the front door** when a package is left
there, with a photo of it, and **Package picked up** when it's gone, with Frigate's photo
of who came. Once a package is seen, the courier's next trips with more aren't greeted
again (`DELIVERY_TRIP_SECONDS`).

A package only arrives or leaves with someone at the door, so the doorstep isn't watched
all the time. It's compared before and after each visit:

1. While nobody is on the porch, Gatekeeper keeps a recent frame from Frigate.
2. Once whoever came has been gone 15 s, it takes another frame and compares the zone in
   the two, after evening out the camera's exposure.
   - If the lighting changed while they were there (a porch light, the camera's night
     mode, a doorbell's white LED), it compares with the last frame from before the visit
     in the same light instead. Gatekeeper keeps one per kind of light it has seen in the
     last two days: night mode, colour, and each brightness. It learns them by itself,
     whatever the camera and lighting.
   - If it has never seen this light, it compares again every minute for 10 minutes, then
     waits up to 12 hours for the light from before the visit to come back.
3. A small open image model scores each changed patch as a package or not, before and
   after. The model is CLIP ViT-B/32 (MIT license): about 150 MB, downloaded once and
   cached with the other models, and about 0.2 s per patch on the CPU. A patch that looks
   like a package now, and didn't before, is a package.
4. After a later visit, a package whose patch changed and no longer looks like a package
   has been picked up.

Packages at the door are kept in `packages.json` (next to the visit log) across restarts,
and the doorstep frames for each kind of light in `package-baselines/`.
Home Assistant gets a *Package* binary sensor (see [MQTT](#mqtt)).

**How well it works depends on your camera's view of the doorstep.** On the rig's 189 visits
in a week with no package, it raised no alert. Packages left out of the camera's view
can't be seen, and a small one at the edge of the frame may be too few pixels: on the rig,
a shoebox in the corner by the door was about 32 px in Frigate's 640x480 frame, right at
the limit. To check yours, leave a box in the zone and walk away, by day and at night.
The log shows each check's scores (`doorstep change at …: package score …`), and the daily
report has the day's numbers.

## The web page

`http://<SERVER_IP>:8098/` (`https://` with `WEB_TLS`) asks for `GATEKEEPER_WEB_PASSWORD`
on its login page, then keeps you logged in on that browser for 30 days from your last
visit (a cookie; only its hash is kept, in `LOG_DIR/web-logins.json`, so a restart doesn't
log you out). *Log out* is at the end of the menu. Scripts can send the password with each
request instead (HTTP Basic, any user name).

**Wrong passwords are limited**, on the login page and HTTP Basic alike:
- Each wrong one waits a second.
- After 5 wrong ones in 15 minutes from one address, its passwords are refused, even the
  right one, until 15 minutes after the first of them.
- After 20 wrong ones in 15 minutes from all addresses together, everyone's are. Behind
  Tailscale every phone arrives from the same address.
- A browser that's already logged in stays logged in throughout, so guesses can't lock you
  out of a phone you already use.
- The log warns when passwords are refused, and the daily report counts the wrong ones by
  address.

Use a password nobody would guess: a few unrelated words is plenty.

**The page answers only to its own names.** Otherwise a website could point a name of its
own at Gatekeeper's address and use a browser at home to reach the page (DNS rebinding).
It answers to:
- addresses, like `SERVER_IP`;
- names only your home network or Tailscale answers for: without a dot (`gatekeeper`), or
  ending in `.local`, `.lan`, `.home`, `.home.arpa`, `.internal` or `.ts.net`;
- the names in `WEB_TLS_NAMES` and `WEB_PUBLIC_URL`, and the [hub's own name](#hub-name);
- as the Home Assistant add-on, everything through Home Assistant (Nabu Casa's address,
  or Home Assistant's own domain), which has already logged you in.

Any other name gets *Gatekeeper doesn't answer to ...*, and the log says which name.
**With a domain of your own** (a reverse proxy in front of Gatekeeper, say), put it in
`WEB_PUBLIC_URL`, so notifications open it too, or add it to `WEB_HOSTS` in `.env`:
`WEB_HOSTS=gatekeeper.example.com`.

**Every page is sent with a Content Security Policy.** Whatever reaches a page, such as a
visitor's words or a name, is escaped, and the policy is a second line: a page runs only
Gatekeeper's own script files, never a script written into the page, and loads pictures,
clips and everything else only from Gatekeeper. Only Gatekeeper's own pages may show it in a
frame. Home Assistant's ingress counts, since it serves the page from Home Assistant's own
address.

### Settings

*Settings* (`settings/`) turns the opt-in features on without editing `.env`:
[threat levels](#threat-levels), the 911 buttons and the address *Text 911* sends
(`EMERGENCY_BUTTONS`, `HOME_ADDRESS`), and [Halloween](#halloween) (on or off, its hours,
treats and press sound).

- What you save there is kept in `LOG_DIR/settings.json` (readable only by Gatekeeper,
  since it holds your address), and replaces the same settings from `.env`. *Use .env's
  settings again* forgets it.
- Settings are read when Gatekeeper starts, so saving restarts it: once no visit is in
  progress, it stops, and Docker (`restart: unless-stopped`) or the add-on's supervisor
  starts it again. It's back in about 30 seconds.
- A saved setting that no longer fits the rest (Halloween's hours after a change in `.env`,
  say) is left out, with a warning in the log; it never stops Gatekeeper from starting.

### The app

The web page installs as an app on a phone's home screen. Its icon opens the Visits page
full screen, without the browser's bars, with Live, Faces and Zones a tap away. Nothing is
kept on the phone: every page comes from the server. Away from home without a way in, the
app says it can't reach Gatekeeper instead of showing the browser's error. It gets
Gatekeeper's notifications too ([In the app](#in-the-app)).

A phone installs it only from a page over HTTPS whose certificate it trusts:
1. Turn on `WEB_TLS` ([Live](#live)). Then reach the page by a name that has a real
   certificate: the [hub's own name](#hub-name), or Tailscale's HTTPS names. Or install
   `web-cert.pem` on the phone as trusted.
2. Open the page. On Android, choose *Install and create shortcut* from Chrome's menu
   (*Add to home screen* before Chrome 150), then *Install*. On an iPhone, choose *Add to
   Home Screen* from Safari's share menu.

With [Tailscale](https://tailscale.com), the app also works away from home, and only your
own devices can reach it. Add the server and the phone to your tailnet, then on the server:

```
sudo tailscale serve --bg https+insecure://<SERVER_IP>:8098
```

The page is published on `SERVER_IP` only, not on `localhost`. Leave Tailscale Funnel off:
it would put the page on the public internet. The app's address is then
`https://<server name>.<tailnet name>.ts.net/`.

The daily report counts how often the app was opened from the home screen, and its *Live*
line how often Live started (HD apart), how long go2rtc took to answer, and any starts that
failed.

### Hub name

Gatekeeper can have a name of its own, `<id>.gatekeeperhome.net`, with a Let's Encrypt
certificate that phones already trust. The app then installs from `https://<id>.gatekeeperhome.net/`
on the home network, with no certificate to install and no warning.

- **The name** is 10 random characters, never anything about your home: every
  certificate's names are published (Certificate Transparency). It points at Gatekeeper's
  address on your home network (`SERVER_IP`), and only a home address is allowed, so it
  works on your home network. Away from home, [Tailscale](#the-app) still works as before.
- **The certificate** is Gatekeeper's own. It makes the key and its own Let's Encrypt
  account, and proves the name is its own with a DNS-01 challenge that Gatekeeper's name
  service publishes. Nothing secret leaves your server. The name's CAA record names
  Gatekeeper's Let's Encrypt account, so no one else can get a certificate for it, not
  even the name service. It's renewed by itself once two thirds of its life has passed
  (day 60 of 90; Let's Encrypt's lifetimes are getting shorter, and this follows), and the
  new one is used without a restart.
- **Without the name service:** once it has a certificate, the name needs only DNS. If the name
  service or Let's Encrypt can't be reached when Gatekeeper starts, it serves the
  certificate it already has and tries them again later.
- **The address `https://SERVER_IP:8098/`** keeps its own self-signed certificate, so
  what's already installed from it keeps working.

**Turning it on:**
1. Get a claim code from Gatekeeper. Hubs come with one.
2. In `.env`, with `WEB_TLS=1`:
   ```
   HUB_NAME_CLAIM=<your claim code>
   COMPOSE_FILE=docker-compose.yml:docker-compose.hubname.yml
   ```
   (With the GPU: `docker-compose.yml:docker-compose.gpu.yml:docker-compose.hubname.yml`.)
   The second file serves the page on port 443 of `SERVER_IP` too, so the address needs
   no port. Nothing else may use that port.
3. `docker compose up -d`. In a minute or two, Gatekeeper's log says
   `hub name: <id>.gatekeeperhome.net points at <SERVER_IP>; certificate until <date>`.
4. Open `https://<id>.gatekeeperhome.net/` on the phone and install the app from there
   ([The app](#the-app)). Log in once more: the new address is a new site to the phone.

To have ntfy's notifications open it too, set `WEB_PUBLIC_URL=https://<id>.gatekeeperhome.net/`
in `.env`. The app's own notifications already open in the app.

**If the phone can't find the name:** some routers drop public names that point at a home
address (DNS rebinding protection), and Gatekeeper's log warns that the name `doesn't
resolve`. Allow `gatekeeperhome.net` in the router's DNS settings (on pfSense and
OPNsense, as a private domain of the DNS resolver: `private-domain: "gatekeeperhome.net"`).

Everything it keeps is in `LOG_DIR/hub-name`, readable only by Gatekeeper: its keys, the
name and the certificate. The daily report gives the name, the address, the days the
certificate has left, and any failed tries.

### Away from home

With **Cloud Plus**, the app works away from home by the same name, with no VPN. Gatekeeper
keeps a tunnel open to Gatekeeper's relay ([cloud/](cloud/README.md#the-relay)). A phone
connects to the hub's name, and the relay passes its connection down the tunnel **still
encrypted**: TLS ends here, with the hub name's own certificate, so the relay never sees a
page, a picture or a password.

- **It turns itself on** when the hub has a [hub name](#hub-name) and Cloud Plus. Without
  Cloud Plus, Gatekeeper checks again every hour. `RELAY=0` keeps it off.
- **Not with a weak password.** Through the relay the page faces the internet, so the tunnel
  stays off while `GATEKEEPER_WEB_PASSWORD` is shorter than 12 characters. The log says so.
  Use a few unrelated words.
- **The hub's name points at the relay while the tunnel is up**, and back at the home
  address when it closes or Cloud Plus ends. Gatekeeper tells the name service which.
  At home too, pages then go out to the relay and back, which is quick. Live still
  goes direct over the home network, and [away from home](#live) through the relay's
  TURN server.
- **Each phone keeps its own address** on the way in, so the
  [limit on wrong passwords](#the-web-page) counts each phone on its own.
- **The log says** `relay: tunnel up through relay.gatekeeperhome.net` when it's open, and
  why when it isn't. Its pass is renewed every hour without phones noticing.

## Visits

`http://<SERVER_IP>:8098/` lists the last
few days at the door, newest first. Each visit shows what Gatekeeper did, in words
(*Greeted, no answer*, *Taken for the household coming out*, *Another trip of a
delivery*, *Recognized as Alex*...), what it heard, and the camera's picture.

**Say what each visit really was:** Amazon, UPS, FedEx, USPS, DHL, another courier, a food
delivery, groceries, the household, a guest, a neighbor, a service visit, a solicitor,
police or officials, someone else, or nobody. Change as many as you like, then tap *Save labels*
at the bottom: one save for the whole page. The labels are kept in
`LOG_DIR/visit-labels.json`. The daily report lists those added each day next to what
Gatekeeper made of the visit, so its mistakes show. They're also the examples for
teaching it to tell visitors apart by sight.

**More about it** (optional, under each label) says the rest:
- what they were doing: coming home, leaving, the dog out or in, the mail, the trash;
- how many people came;
- what they carried: a box, shopping bags, food, a backpack, a purse, a lunch bag, a drink,
  a dog on a leash;
- what they wore: a uniform or work clothes, a safety vest, a hood, a covered face;
- a note.

These details matter most for the household. Someone coming home from work with a backpack
and a lunch bag looks like a delivery to the camera, and these are the examples that teach
the difference. What they carried and wore also checks what the conversation model says it
saw.

With [recordings](#recordings) on, each visit links to its clips: tap one to watch it,
with sound, in the phone's or browser's own player.

The page needs no script of its own and works on a phone, like the faces page (`faces/`,
linked from it). Pictures come from the camera's snapshots of each visit while it keeps them; a
visit that started with a doorbell press, before anyone was seen, shows the frame sent
with its notification (kept `AUDIO_RETENTION_DAYS`). A press during a visit is part of
that visit, so it has no label of its own.

## Live

`http://<SERVER_IP>:8098/live/` shows the door now, with sound, in the browser (WebRTC).
*Normal* is the camera's low-resolution stream, light on a phone; *HD* is its full
resolution. The sound starts muted, as browsers want: tap *Sound on*.

go2rtc's API stays private. The browser's offer goes to Gatekeeper's page, behind its
password, which asks go2rtc for the stream. Only go2rtc's WebRTC port, 8555 (TCP and UDP),
is published on `SERVER_IP` to carry the video and sound, and only for sessions started
that way. The camera's audio is AAC, which WebRTC can't carry, so go2rtc's
`<camera>_live` streams (`go2rtc/go2rtc.yaml`) make it Opus while someone watches. They
take the video straight from the camera's stream and only the sound through ffmpeg, so the
picture is up within a second or two. The rest is the camera's next full frame: the low
resolution sends one every few seconds on many cameras.

**Away from home** (Cloud Plus, with the [relay tunnel](#away-from-home) up), Live works
too, talking back included.
- **The page gives the phone the relay's TURN server**, with credentials good for a few
  hours. The hub gets them from the name service.
- **Gatekeeper adds the home's public address to go2rtc's answer.** It learns that address
  from the relay's own STUN server, never a third party's.
- **A phone that can't reach go2rtc directly relays through TURN** to that address. No
  port forwarding is needed: go2rtc's own packets open the way out through the router.
- **The video and sound stay encrypted end to end** (DTLS-SRTP), so the relay only passes
  them on.

The log says `relay: Live away from home goes through the relay` the first time. Without
Cloud Plus nothing changes: no STUN lookups and no TURN.

**From a notification.** Tapping a Gatekeeper notification opens the Live page, so you see
who it is and can talk to them at once (the login is remembered).

**Talking back.** Tap *Talk* and your phone's microphone goes to the doorbell's speaker
(go2rtc's talk stream, the one Gatekeeper speaks through). The moment you start,
Gatekeeper steps out: the conversation it's having at the door ends at once, and it greets
nobody while you talk (a visitor arriving is still notified). The page renews that every
10 s while you talk; if it closes, Gatekeeper is back 30 s later. Connecting the microphone
takes about a second: the page says so, and tapping *Cancel* stops it. The camera plays your
voice a moment after you speak, from its own buffer: about 2.4 s on a Reolink doorbell, the
same as for Gatekeeper's voice. So leave a pause for the answer, as on a walkie-talkie.

Browsers give the microphone only to an HTTPS page, so talking back needs `WEB_TLS=1`.
The page is then at `https://<SERVER_IP>:8098/` (an old `http://` link is sent there). It
uses a self-signed certificate that Gatekeeper makes once, naming `SERVER_IP`, and keeps in
`LOG_DIR/web-tls/`. Each browser warns about it once; accept it, or install
`web-cert.pem` as trusted on your phone to stop the warning.

## Zones

`http://<SERVER_IP>:8098/zones/` shows the camera's picture with the zones Gatekeeper uses
drawn on it: where visitors are greeted (`TRIGGER_ZONES`), the front door (`DOOR_ZONE`) and
the doorstep checked for packages (`PACKAGE_ZONE`). To draw one, pick it and click its
corners on the picture in order (or type the points, `x,y` from the top left as fractions
of the picture), then tap *Save zones*. They're kept in `LOG_DIR/zones.json` and apply at
once.

A zone you haven't drawn is Frigate's, read from Frigate's config, so with Frigate nothing
changes until you draw one; clearing it goes back to Frigate's. Gatekeeper's own
perception, the household-at-the-door check and the doorstep check use these shapes.
Which of Frigate's events start a visit is still decided by Frigate's own zones, so keep
the two alike while Frigate starts the visits.

## Own perception starting the visits

With `PERCEPTION=own`, Gatekeeper's own perception starts the visits instead of Frigate's
events, and Frigate isn't needed. Everything Gatekeeper used Frigate for comes from its
own parts:
- **who's there:** its own perception's tracks;
- **zones:** those drawn on the [Zones page](#zones);
- **the latest frame** (the doorstep check, the Zones page): its own perception's newest
  frame;
- **snapshots** (notifications, who came for a package): each person's best picture, the
  frame where the detector was surest of them;
- **pictures on the Visits page and frames for the delivery guess:** its own
  [recordings](#recordings), when `RECORDING` is on.

If `FRIGATE_API` is set, Frigate still stands in for zones not drawn on the Zones page and
for the pictures of visits from before the switch; set it empty when there's no Frigate.

**How it compares on the rig.** Detections from 65 porch visits over two days were
replayed through own perception and Gatekeeper's own visit logic, then compared with what
Gatekeeper did with Frigate's events. 45 of 50 were greeted (or not) the same. Of the
other 5:
- 2 were the household, recognized by face (not part of the replay).
- 2 were the household going out and coming back in, which own perception's tracks
  caught and Frigate's didn't.
- 1 was a courier who came 235 s after someone left by the door, so they were taken for
  them coming back.

## Recordings

With `RECORDING=1` (and `OWN_PERCEPTION=shadow`), Gatekeeper keeps its own clips of the
door: one each time its own perception sees someone, from 3 seconds before they appeared
until 2 seconds after the last of them has gone (5 minutes at most). The camera's
high-resolution stream goes into the clip as it came, so nothing is re-encoded (a few
percent of a core); the doorbell's microphone is added as AAC. Each person seen also gets
a full-resolution picture, the frame where the detector was surest of them. It's how our
hub will keep recordings without Frigate.

Clips are kept in `CLIP_DIR` (`gatekeeper/clips/` under `DATA_DIR` in the compose stack),
a folder a day: `<start>.mp4`, `<start>.json` (when, and each person's track, zones and
picture) and `<start>-<n>.jpg`. From the Reolink that's about 4 Mbit/s, so a 30-second
visit is about 16 MB. They're deleted after `CLIP_RETENTION_DAYS` (7). Clips hold
visitors' faces and voices: keep them only as long as you need. The daily report counts
the day's clips, their minutes and size, and any that failed.

## Household faces

With `FACE_RECOGNITION` on, Gatekeeper recognizes the people you enroll. When one of them
walks up, they aren't greeted, and you get a quiet notification, *Alex at the front door*.
If they're recognized only after the greeting started, the visit stops there, as long as
they haven't said anything. A doorbell press always gets a full visit.

**How it works.** Gatekeeper keeps the last few seconds of the camera's high-resolution
stream (2560x1920 on the Reolink). While Frigate sees someone, it decodes from just before
they appeared, a few frames a second. It finds faces with YuNet and recognizes them with
SFace, two small open models from OpenCV Zoo (MIT and Apache-2.0, about 40 MB, downloaded
once). Both run on the CPU, and decoding plus recognition uses about one core, only while
someone is on camera. Faces are found on a 640x480 copy, but each is read from the full
frame. That's why it does better than recognizing from Frigate's 640x480 detect stream:
a face is big enough to recognize while they're still on the walkway.

**What's stored.**
- **Enrolled people:** 128 numbers per face in `FACE_DIR/gallery.json`, no pictures.
- **Faces kept for enrollment:** for `FACE_CANDIDATE_DAYS`, in `FACE_DIR/candidates/`, up
  to 8 per visit. They come from people who went in by the front door (`entered`), came back
  soon after leaving (`returned`), were recognized, or walked up while you asked to capture
  faces. Each is kept twice: aligned at 112x112 for recognition, and as a sharper picture
  from the full frame for the page.
- **Nobody else's face is stored.** Visitors' faces are compared in memory and forgotten.
- **Purge:** `purge` deletes everything (below).

**Enrolling.** Only enroll people who agreed to be recognized. Faces are biometric data,
regulated in some places (Illinois, Texas, Washington, the EU and the UK). After a few days
of the household coming and going, open the faces page: `http://<SERVER_IP>:8098/faces/`.
- **Faces to enroll:** the kept faces, grouped by person. Untick any face that isn't them,
  pick or type their name, tick that they agreed, and enroll. Faces that aren't the
  household can be deleted.
  - **Grouping:** one track's faces are always one person. Tracks are then grouped by how
    alike their faces are.
  - **Names:** once someone is enrolled, a group that clearly looks like them comes with
    their name filled in. Otherwise the closest names are shown, and you choose.
- **Capture at the door:** for someone the camera hasn't caught going inside. Tap it, walk
  up to the doorbell, and look at it for a few seconds. Your faces appear on the page.
- **Enrolled:** who is enrolled, each with *Forget*. *Delete every face* purges everything.

The page has no scripts and works on a phone. Every change needs a token from the page,
so another website can't make one through your browser. It's plain HTTP on your network,
so don't publish its port beyond it.

The same from the command line:

```bash
docker exec -it gatekeeper python -m gatekeeper.face_admin candidates
# Look at gatekeeper/faces/review/group-<n>.jpg (under DATA_DIR), then:
docker exec -it gatekeeper python -m gatekeeper.face_admin enroll Alex 1 4 --consent
docker exec -it gatekeeper python -m gatekeeper.face_admin list
docker exec -it gatekeeper python -m gatekeeper.face_admin forget Alex
docker exec -it gatekeeper python -m gatekeeper.face_admin purge
```

One person usually comes out as several groups, for daylight, night and the porch light.
Enroll all of them under the same name: faces from more kinds of light recognize them more
often. Run `candidates` again after a week or two to add more.

**How well it works on the rig.** A week of greeted visits, each matched against the
faces from the other days: of 70 visits, 28 showed a face big and sharp enough, and 16
were recognized, 12 of them before the greeting. Nobody was taken for someone else. In
daylight the rig's camera looks into a bright sky, and faces on the walkway are often too
dark to recognize. At night, under the porch light, they're clear. The daily report counts
the recognitions and how often a face was seen.

## Knocks

Some visitors knock instead of ringing, and some aren't seen at all: one walked up along the
house, out of the camera's view, knocked, and was never on camera. With `KNOCK_LISTENER=shadow`,
Gatekeeper listens for knocks and logs each one, with whether anyone was on camera and
whether a visit was running. Knocks show on the Visits page and in the daily report.

With `KNOCK_LISTENER=on`, a knock also counts as a doorbell press. While no visit is
running, it starts one, greeted and notified like a press (*Knocked.*, with the door's
tag), whether or not anyone is on camera. Just after a visit, it gets the pressed reply.
During a visit it's only logged, since that visitor is already being talked to. The
greeting is one of the usual lines, not one that mentions the bell.

The audio tap hears the door all the time. A cheap check finds sharp sounds; only those
2 seconds go to a sound classifier (AST, trained on AudioSet, BSD-3-Clause, ~350 MB,
downloaded once), which tells a knock from a door closing, footsteps, voices or a passing
car. On the rig's test, 4 of 4 sets of knocks were heard (scores 0.59–0.92), and nothing
else in the 15 minutes around them scored over 0.05. The classifier needs an NVIDIA GPU
([GPU](#gpu-nvidia)): about 0.1 s a check there, against about 12 s on a CPU core.
Each hour Gatekeeper logs how many sounds it checked and the top score; the daily report
adds them up (*Knocks heard (shadow): 0; 37 sound(s) checked to Mon 18:17, top score 0.04*), so
a quiet day reads apart from a listener that isn't hearing anything. The hours run from when
Gatekeeper started, so the window's first one can begin before the report's window; when the
top score comes from that hour, the line says so. The window's last hour can end up to an hour
before the report runs: sounds after the time the line gives are counted the next day, so a
knock heard then can score above the top score.

## Delivery guess (shadow)

With `DELIVERY_GUESS` on, Gatekeeper guesses whether each greeted visitor was a delivery,
whether they started the visit by walking up, ringing or knocking (a press with nobody on
camera has nobody to look at, so it gets no guess).
For now it only shows the guess: on the Visits page next to your label, and in the daily
report, which says how often the two agree. Nothing at the door depends on it yet.

A minute after the visit, it looks at the person at the 3 moments they were closest to the
camera, in full resolution from the recording. SigLIP (Google, Apache-2.0, ~200 MB,
downloaded once) scores how much they look like a courier (a uniform, a box, grocery bags,
a pizza) rather than the household. It adds how they moved (left the way they came, or
walked away when greeted) and whether a package was left. Only the scores are kept
(`LOG_DIR/visit-guesses.json`), never the pictures.

On the rig's first labelled visits, looks alone weren't reliable: the household carries
bags and boxes too, and at night the camera loses colour. Couriers did move differently,
walking up, not answering and going back down the walk, so the guess uses both. Your labels
show whether it's right often enough to be trusted with the greeting and the notification.

## Conversation model (shadow)

Today Gatekeeper's replies are fixed lines, chosen by the words it hears. The next step is a
small language model that talks with the visitor, runs in the house, and keeps the house
rules: never saying whether anyone is home or when they'll be back, never offering to open
the door or sending anyone around the property, and a firm line for suspicious visits.
Untrained models small enough for a home hub broke those rules often. Trained on a few
thousand made-up visits, they didn't.

With `CONVERSATION_MODEL=shadow`, the model only watches. After each visit it's asked what
it would have said at each turn. It's told what Gatekeeper knew then: the time, a press or
a knock, the earlier exchanges and the visitor's words, but not yet what the camera sees.
Its answers are checked against the house rules (`house_rules.py`) and kept in
`LOG_DIR/conversation-model.json`. The Visits page shows them under each visit. The daily
report counts how often its kind of visit agrees with Gatekeeper's and with your labels,
how often it would have warned someone off (and which visits, by time), and any line that breaks a rule. Its time per turn is the model's own: a turn asked while its server
was starting or loading is timed from the ask that was answered, and the report counts the
waits apart. Nothing at the
door depends on it yet.

It runs in llama.cpp's server (the `conversation-model` service), so visitors' words never
leave the house. Put the model file (a `.gguf`) in `${DATA_DIR}/gatekeeper/conversation-model`,
then in `.env`:

```
COMPOSE_PROFILES=conversation-model
CONVERSATION_MODEL=shadow
CONVERSATION_MODEL_FILE=<the file's name>
```

With `docker-compose.gpu.yml` it runs on the GPU: a trained Qwen3-1.7B (1.1 GB) took 1.6 GB
of a GTX 1660 Ti's memory and answered in under a second. A trained Gemma 4 E2B (3.2 GB) took
about as much, since llama.cpp keeps its per-layer embeddings in CPU memory, and answered in
about a second. On a CPU it's slower, which is fine in shadow. The trained models aren't
published yet. With Gemma 4 E2B those embeddings take about 1.5 GB of the host's memory:
see [Host memory](#host-memory).

**What the camera saw.** Gemma 4 can see. Training only changed its language layers, so the
base model's vision file (its `mmproj` `.gguf`, from the same place as the base model) works
with the trained model too. Put it beside the model and set `CONVERSATION_MODEL_MMPROJ=<its
name>` in `.env`. After the turns, the model is then shown the visit's picture and asked to
describe the visitor the way its training visits did: how many people, what they carry, a
uniform, a vehicle, the face. The Visits page shows the line under its answers, and the daily
report counts the pictures it described.

- **Only what it saw is kept.** On public test photos, Gemma 4 E2B saw the boxes, bags,
  high-visibility vests, a police uniform and a face mask. It missed company uniforms (a UPS
  driver's brown, a USPS sweater) and said "no uniform" instead. So the parts that say
  something isn't there are dropped.
- **What it says it saw needs checking too.** On a week of a test home's pictures, it
  described every one, in about 2 s each (0.7 GB more GPU memory, on a GTX 1660 Ti). It
  never gave the household a uniform or a vest. But it had them carrying a box or package
  in two of every three pictures, so what someone carries isn't a sign of a delivery yet.
  The Visits page is where to judge it.
- **It isn't told to the model at each turn yet.** The model was trained on camera lines that
  say everything. A line without a uniform would read as "no uniform", and an honest courier
  as a story the camera contradicts. The turns keep the "no other details" line until the
  model is trained on a camera that misses things.

## Own perception (shadow)

Today Frigate tells Gatekeeper where people are. Gatekeeper is getting its own perception,
so that our hub needn't carry Frigate and its GPL model. `OWN_PERCEPTION=shadow` runs it
next to Frigate: it logs what it sees and changes nothing about visits.

**How it works.** It reads the camera's low-resolution stream (640x480) and keeps only the
newest frame, so a slow CPU skips frames and never falls behind. A few times a second, a
cheap motion check looks at the frame. Only if something moved, or someone is being
tracked, does the frame go to the person detector: YOLOX-tiny (Apache-2.0, 20 MB,
downloaded once and checked). On the rig's footage it was as good as Frigate's YOLOv9.
A box that lies mostly inside a bigger one is part of that person (the upper body of
someone bending over, at the edge of the picture or half behind a pillar), not someone
else. Detections become tracks, and each track walks through Gatekeeper's
[zones](#zones). When a track ends, the log says so:

```
own perception: person track 1800000000.123456-own3 start=1800000000.1 end=1800000019.4 zones=porch,door path=(0.31,0.62)->(0.86,0.97) best=0.88 hits=41 moved=0.65
```

`moved` is how far the track got from where it started, as a fraction of the frame: someone
who walks up and back out ends near their start but still moved, a still object taken for a
person never leaves it. The daily report shows it for each porch track Frigate didn't have.

Every hour it logs how many frames it looked at, how long the detector took and where it
ran. The daily report compares the tracks with Frigate's porch arrivals: those it saw in
the zone, saw elsewhere, or missed, and its porch tracks that Frigate had no arrival for.
Each miss says how long Frigate saw the person and how close own perception's nearest
track was (seconds before or after, and the visit it started), so someone just greeted
whose track ended a moment early can be told from someone nobody saw.
Each arrival it saw elsewhere gives the zones its tracks saw and any visit they started:
starting the visits, one with no visit is someone at the door nobody greeted.

**Where the detector runs.** With the [GPU override](#gpu-nvidia) it runs on the NVIDIA GPU,
at Frigate's 5 frames a second. On the rig's GTX 1660 Ti that's about 19 ms a frame, and
the whole thing uses under a tenth of a core. Without a GPU it runs on the CPU, at 3 frames
a second in the compose stack: on the rig's 2015 desktop CPU, about 265 ms a frame. That's
0.15 of a core on a still day. In the wind, though, swaying leaves pass the motion check on
most frames, and it takes 1.5 cores.

**How well it matches Frigate on the rig.** Frigate's clips of 60 recent person events were
replayed through it at 3 frames a second. All 45 porch arrivals were seen on the porch, and
39 of the 40 people Frigate saw at the door were seen there too.

## MQTT

The broker requires a login. The `mqtt-auth` service writes Mosquitto's password file from
the three `MQTT_*_PASSWORD` values in `.env` each time the stack starts, and
`mosquitto/config/acl` limits each account to its topics:

| Account | May use |
|---------|---------|
| `frigate` | `frigate/#` |
| `gatekeeper` | reads `frigate/#`; writes `gatekeeper/#` and `homeassistant/#` |
| `homeassistant` | everything (for the Home Assistant MQTT integration) |

Gatekeeper publishes (all retained):

| Topic | Payload |
|-------|---------|
| `gatekeeper/status` | `online`, or `offline` (last will) |
| `gatekeeper/<camera>/state` | `conversation` during a visit, else `idle` |
| `gatekeeper/<camera>/visit` | The latest visit record (JSON, as in `events.jsonl`) |
| `gatekeeper/<camera>/package` | `on` while a package is at the door, else `off` (with [package alerts](#package-alerts)) |

Gatekeeper listens on `gatekeeper/<camera>/quick_reply` for a [quick reply](#quick-replies):
`coming`, `later` or `no_thanks` answers the latest visit; `{"reply": "coming", "event_id":
"..."}` answers a given one.

With Home Assistant's MQTT integration connected to the broker, a **Gatekeeper** device
appears automatically with a *Last visitor* sensor (classification, with the transcript and
reply as attributes), a *Conversation* binary sensor, a *Say: …* button per quick reply,
and, with package alerts, a *Package* binary sensor.

## Health

`GET http://<host>:8099/healthz` returns `200` with `{"status": "ok", ...}` when Gatekeeper
is connected to MQTT, its session loop is running and no visit is stuck; otherwise `503`
with the problems listed. The image's Docker `HEALTHCHECK` uses it, so `docker compose ps`
shows `healthy`/`unhealthy`. Docker doesn't restart unhealthy containers by itself, so on an
internal hang lasting `HANG_EXIT_SECONDS` Gatekeeper exits and `restart: unless-stopped`
brings it back. An MQTT outage only reports unhealthy, since the client reconnects by itself.
With `PERCEPTION=own`, own perception's look loop not passing for
`OWN_PERCEPTION_STALL_SECONDS` is a hang too (*own perception stalled*, and
`own_perception_age_seconds`): nobody at the door would be seen. It isn't counted
before the model has loaded.
`audio_tap` is `ok`, `down` or `off`; while it's down, visits fall back to recording a fixed
window, so it doesn't make Gatekeeper unhealthy.

## Visit log

Every visit adds one JSON line to `events.jsonl`:

```json
{"ts": 1790897594.14, "event_id": "1790897570.2776-z44iqa", "camera": "front_door",
 "outcome": "completed", "classification": "likely_delivery",
 "transcript": "I have a package.", "response": "Thank you. Please leave the package at the door."}
```

`outcome` is `completed`, `reply_failed`, `talkback_busy` (another visit was in progress),
`talkback_failed`, `talkback_unavailable`, `timeout`, `error`, `pressed_during_visit`, or
`left` (someone came out of the front door and walked away; see `DOOR_ZONE`),
`stepped_out` (came out of the front door and went back in),
`returned` (someone walked up soon after; see `RETURN_WINDOW_SECONDS`), `entered`
(greeted, then went in by the front door without answering; see `DOOR_ZONE`), or
`household` (recognized by face; `details` has `name`, and `greeted`: whether the
greeting had started; see [household faces](#household-faces)).
`package_delivered` and `package_picked_up` lines record a [package](#package-alerts)
left or taken. They have `trigger` `package`, `event_id` `package-<time>` (the same for
both lines of one package), and `details` with the package's `box` in Frigate's 640x480
frame, its `score` and `since`.
A `quick_reply` line records a [quick reply](#quick-replies) to the visit with the same
`event_id`. Its `details` hold `reply`; `result` (`said`, `too_late`, `busy`: a visit held
the speaker until the window ended, or `failed`); `after_seconds` (since the notification);
and `present` (whether Frigate still saw someone).
`trigger` is `person`, `button`, `quick_reply` or `package`. `turns` is how many times Gatekeeper listened: if the
visitor says nothing, the no-answer reply asks again and Gatekeeper listens once more.
`endpoint` is how listening ended: `answered` (they spoke, then fell silent), `no_input`,
`max`, `tap_lost`, or `window` (a fixed recording, without the audio tap). `reply_latency`
is the seconds from the end of their answer to the reply (or a conversation's first
question) starting to play; the camera adds
its own ~2.4 s before it's heard.

## Data

| Path (under `DATA_DIR`) | Contents |
|-------------------------|----------|
| `gatekeeper/audio/in/` | Captured visitor audio clips |
| `gatekeeper/audio/out/` | Synthesized TTS files |
| `gatekeeper/logs/events.jsonl` | Today's visit log (JSON Lines); earlier days are rotated to `events-YYYY-MM-DD.jsonl` |
| `gatekeeper/logs/zones.json` | The [zones](#zones) drawn on the Zones page |
| `gatekeeper/clips/` | Gatekeeper's own [recordings](#recordings), a folder a day |
| `gatekeeper/cache/` | Kokoro, Whisper and face model cache |
| `gatekeeper/faces/` | [Household faces](#household-faces): enrolled people and faces kept for enrollment (mode 600) |
| `frigate/config/` | Frigate database, model cache and secrets (`config.yml` comes from the repo) |
| `frigate/storage/` | Frigate recordings, clips and snapshots |
| `mosquitto/data/`, `mosquitto/log/` | MQTT broker persistence and log |

## Running a rig

`scripts/rig/` keeps a live install checked and up to date. The project's own rig runs it
from cron, as a user in the `docker` group:

```
# Deploy every merge to main, within a minute or two
* * * * * /docker/stack/scripts/rig/deploy.sh >> ~/.local/state/gatekeeper/deploy.log 2>&1
# The daily report, and an hourly check that recordings have audio (it restarts Frigate)
0 1 * * * /docker/stack/scripts/rig/daily-report.sh >> ~/.local/state/gatekeeper/rig.log 2>&1
7 * * * * /docker/stack/scripts/rig/audio-check.sh >> ~/.local/state/gatekeeper/rig.log 2>&1
```

- **The daily report** (`daily-report.sh`; the checks are in `src/gatekeeper/report.py`)
  looks at the last 24 hours. It checks that:
  - every porch arrival was greeted, and every visit was notified within 3 s;
  - there were no hangs, restarts or errors in Gatekeeper's log;
  - recordings had audio;
  - Frigate got camera frames and detected in time;
  - with own perception starting the visits, no hour went by with the camera blind (its
    stream under 1 fps for a whole stats hour), and its stream wasn't down for 10 minutes
    or more at a stretch (its reconnect warnings): nobody at the door could have been seen;
  - Whisper ran on the device it should and answered fast enough;
  - every deploy went through.

  It also gives the host's memory and swap in use, and how often the slowest answer waited
  on the disk ([Host memory](#host-memory)).

  It lists every visit with what was heard and the reply, and the log's warnings and
  errors grouped by kind. A deploy that recreates a container keeps its old log first
  (`~/.local/state/gatekeeper/logs/`, two days), so the report still covers the whole day; a
  container recreated by hand only has its log since then, and the report says so. It sends the summary via ntfy and keeps the full report (JSON and
  Markdown) in `~/.local/state/gatekeeper/reports/`.
- **Recording audio** (`audio-check.sh`): after a short camera dropout, Frigate's
  recordings can lose their audio until Frigate restarts. The hourly check restarts it
  then, once no visit is in progress, and sends a quiet notification when that brings the
  audio back. If it doesn't, the camera's own stream is likely broken, and you get an
  alert. It restarts Frigate at most every 6 h, and alerts at most every 6 h. The daily
  report's `recording_audio` check stays green for up to 2 silent hours that the check fixed
  (every restart brought the audio back); more, or an alert, fail it.
- **Publishing** (`publish-report.sh`): with `RIG_REPORTS_REPO` in `.env` (the SSH URL of a
  **private** repository), each report is pushed there with a deploy key
  (`~/.ssh/gatekeeper-reports`, or `RIG_REPORTS_KEY`). Reports hold visit times and what
  visitors said, so never send them to a public repository. The project's reviewer reads
  them there, files issues and opens pull requests.
- **Auto-deploy** (`deploy.sh`) follows `main` (or `DEPLOY_BRANCH`):
  - It builds while the old containers keep running.
  - It restarts once no visit is in progress, and only what changed.
  - It then checks that Gatekeeper turns healthy and Frigate gets camera frames. If not, it
    rolls back and alerts.
  - It only moves forward along the branch. While the checkout is on another branch (to
    try something) or has local changes, it waits, and says so once.
  - `touch ~/.local/state/gatekeeper/deploy-paused` pauses it.

## Development

The app is the `gatekeeper` Python package in `src/gatekeeper/`. The Home Assistant add-on
([Gatekeeper-HA](https://github.com/Gatekeeper-HA/Gatekeeper-HA)) installs the same package
from a tagged release of this repo.

**Perception.** What watches the door is behind `gatekeeper.perception`: person events,
zones, the camera's latest frame, and snapshots. Today Frigate provides it
(`frigate.FrigatePerception`, the only module that knows Frigate). Our own hub will have
its own perception behind the same interface, and Frigate stays supported for installs
that run it. New features use `perception`, not Frigate.

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"     # core + test tools; no torch or aiortc needed
ruff check src tests
pytest --cov
```

The speech (`faster-whisper`, `kokoro`) and talkback (`aiortc`) dependencies are optional
extras, imported lazily, so the core logic is tested without them. The image installs
everything from `requirements.lock` (and the GPU image `requirements-cuda.lock` too), made by
`scripts/lock.sh` with [uv](https://docs.astral.sh/uv/):

- **After changing dependencies** in `pyproject.toml` or `requirements-cuda.in`:
  `scripts/lock.sh`. Each package keeps its pinned version where it still fits.
- **To move everything to its newest version:** `scripts/lock.sh --upgrade`.
- **Only releases at least 7 days old are used** (`COOLDOWN_DAYS`). A broken or malicious
  release usually comes to light and is pulled within days, before it could reach a hub.
  The cutoff is at the top of each lock file.

### Keeping dependencies current

Everything Gatekeeper is built from moves to its newest release once that release is **at
least 7 days old**, and to a **new major version once that major is 30 days old**. A broken
or malicious release usually comes to light within days, and a new major is where breaking
changes go. Each move arrives as a pull request; merging it deploys to the rig.

- **The image's Python packages:** every Monday, `.github/workflows/deps.yml` runs
  `scripts/lock.sh --upgrade` and opens one pull request listing what moved.
  - A package whose next major isn't 30 days old yet keeps its major. It still gets the
    major's newer releases, and the lock and the pull request name it (*held back:
    smart-open<10*).
  - A major is a version's first number, or the second in a 0.x one (0.13 to 0.14 may
    break anything). Calendar versions (2026.11.20) have none.
  - Dependabot holds majors back for its pip files only; it can't for Actions or images.
- **Everything else, through Dependabot** (`.github/dependabot.yml`):
  - **GitHub Actions.**
  - **The Dockerfiles' base images.** Python moves only within 3.13 there: a new Python
    version is a change of its own.
  - **The compose files' images, one pull request each.** Frigate gets only its patch
    releases; its upgrades are done by hand, since they change its config.
  - **The pinned tools** (`cloud/requirements.txt`, `.github/image-check/requirements.txt`).
- **The image check** (`.github/workflows/image.yml`) runs on every pull request that changes
  what goes into the image, and every Monday on `main`. It builds the image, then:
  - runs the test suite inside it;
  - loads and runs Gatekeeper's models (`scripts/image-check.py`): Kokoro speaks, Whisper
    must hear it, the knock and package models run;
  - resolves the GPU image's CUDA libraries;
  - checks every package against known vulnerabilities (pip-audit).

**`DEPS_TOKEN`:** the weekly pull request is opened with a token of the owner's, since one
opened with the workflow's own token wouldn't run CI. To set it up:
1. **Make the token.** In GitHub, go to **Settings → Developer settings → Fine-grained
   tokens → Generate new token**, with:
   - Resource owner: `Gatekeeper-HA`;
   - Repository access: only `Gatekeeper`;
   - Permissions: **Contents** and **Pull requests**, both read and write;
   - Expiration: a year, with a reminder to renew it.
2. **Save it:** in the repository, **Settings → Secrets and variables → Actions → New
   repository secret**, named `DEPS_TOKEN`.
3. **Try it:** **Actions → Dependencies → Run workflow**.

```bash
# Rebuild after code or dependency changes
docker compose up -d --build gatekeeper

# View live logs
docker compose logs -f gatekeeper
```

## Contributing

Contributions are welcome: see [CONTRIBUTING.md](CONTRIBUTING.md). Your first pull request
asks you to agree to the [Contributor License Agreement](CLA.md).

## License

AGPL-3.0 — see [LICENSE](LICENSE)
