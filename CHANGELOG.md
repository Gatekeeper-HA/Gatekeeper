# Changelog

All notable changes to this project will be documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## [Unreleased]

### Added
- **Daily report: how far each porch track Frigate didn't have moved** (#250). Own
  perception's track line logs `moved=`, the farthest its path got from where it started (a
  fraction of the frame), and the *Own perception* line shows it next to each extra track's
  score and length (*0.43, 36.9 s, moved 0.02, visit: completed*). A still object or shadow
  taken for a person never leaves its start; someone who walks up and back out does. Data
  for #147's minimum before such a track starts a visit; no threshold yet.

## [0.4.0] - 2026-12-09

Gatekeeper on your phone, and the first steps to a hub of our own. The web page has the
visits with their pictures and clips, Live to see the door and talk to whoever is there,
the household faces, the zones and the settings. It installs as an app with its own
notifications. A hub name gives it a certificate phones trust, and with Cloud Plus it works
away from home through the relay. At the door: household faces, package alerts, quick
replies, threat levels with 911 buttons, Halloween, and greetings with some personality.
Own perception, recordings and zones let Gatekeeper run without Frigate, and a knock can
start a visit. The delivery guess and the conversation model run in shadow. Python 3.13,
with dependencies kept current after a 7-day cooldown. All of it ran on the project's rig,
at a real front door, before the release.

### Added
- **The owner is told when the camera's video stops** (#238). A doorbell that drops off the
  network (Wi-Fi, the router) left Gatekeeper healthy and silent for hours: nobody at the
  door could be seen, and only the daily report said so. With own perception on, no frame
  for `CAMERA_DOWN_ALERT_MINUTES` (default 15, `0` = off) sends one notification, and a quiet
  one when the video is back (`camera_watch.py`).
- **Daily report: a *Live* line** (#231): how many times the Live page started (HD apart),
  go2rtc's answer time (median and max) and the starts that failed, from `live.py`'s
  `live view started` lines. Nothing on days nobody opened Live.
- **Daily report: camera outages shorter than an hour.** Own perception's `stream ended;
  reconnecting` warnings less than 2 minutes apart make a stretch; one of 10 minutes or more
  is an outage (`own_perception.outages`, *stream down N min (from … to …)*), and
  `camera_watched` fails on it when own perception starts the visits. The hourly blind
  hours missed an outage shorter than a stats hour (#216).
- **Daily report: each deploy names the pull requests it took.** Several merges a minute or
  two apart go live in one deploy, which was named only after its last commit: an image bump
  riding along was invisible. `deploy.sh` now records `prs` (oldest first) and the *Deploys*
  line lists them, e.g. `77b6dfb deployed (#207, #179)` (#214).
- **Live away from home, through the relay's TURN server** (Cloud Plus; README, *Live*).
  - While the relay tunnel is up, the Live page gives the browser the relay's STUN and TURN
    servers, with credentials from the name service (`POST /v1/hubs/<id>/turn`). The hub
    keeps them until an hour before they end.
  - Gatekeeper adds the home's public address to go2rtc's answer, next to its home-network
    candidate. It learns the address from the relay's own STUN server, rechecked every
    10 minutes.
  - A phone that can't reach go2rtc directly relays through TURN to that address. go2rtc's
    own packets open the router, so there's no port forwarding.
  - Talking back works the same way. Without Cloud Plus nothing changes.
  - The relay's TURN server allows 12 allocations per set of credentials, up from 4: a Live
    view with talking back can take four, and every phone of a hub shares them.
- **A hub's name follows its tunnel** (Cloud Plus). Once the tunnel is up, the hub has the
  name service point its name at the relay (`PUT /v1/hubs/<id>/route`, A and AAAA). When
  the tunnel closes or Cloud Plus ends, the name points back at the home address, which
  the service now remembers. A hub that's off can't say so, so the service's sweep sends
  home the names of hubs whose Cloud Plus has ended. The hub's DNS check no longer warns
  when its name is the relay's.
- **The web page away from home through the relay, with Cloud Plus** (`tunnel.py`; README,
  *Away from home*).
  - Gatekeeper keeps a tunnel open to the relay with SniTun's client (the new `remote`
    extra). Each time it connects, it asks the name service for a pass, signed with the hub
    name's key. Without Cloud Plus it asks again hourly. A new tunnel replaces the old one
    5 minutes before its pass runs out.
  - Each phone's connection reaches the web page's server through a socket pair, with the
    phone's own address, so the login limit and the log see the phone. TLS still ends on
    the hub.
  - It stays off while the web page's password is shorter than 12 characters, and with
    `RELAY=0`.
  - Tested end to end with SniTun's own relay and client:
    - a phone reaches the login page by the hub's name, over IPv6;
    - its wrong passwords count against its own address;
    - six renewals in a row go unnoticed.
- **Daily report: the relay** (#228). A *Relay* line (`relay` in the JSON) from the
  tunnel's `relay: …` log lines: up through the relay, or off and why (no Cloud Plus, a
  short password, `RELAY=0` logs nothing); how often it came up, closed or couldn't connect;
  where the hub's name points; and whether Live away from home goes through the relay, with
  TURN refusals.
- **Daily report: arrivals own perception saw elsewhere say where.** Each of Frigate's porch
  arrivals that own perception's tracks saw only outside the trigger zones
  (`own_perception.elsewhere_near`) gives Frigate's event length, the zones its tracks saw,
  and any visit they started. Starting the visits, such an arrival with no visit is someone
  nobody greeted, which the line used to give as a bare count (#197).
- **Daily report: own perception's misses say how close it came.** Each of Frigate's porch
  arrivals own perception missed (`own_perception.missed_near`) gives Frigate's event
  length and own perception's nearest track: seconds before or after, whether it was in a
  trigger zone, and the visit it started. Someone just greeted whose track ended a few
  seconds before Frigate's event no longer reads like a stranger nobody greeted (#193).
- **Daily report: labels that disagree with a face recognition** (#175). A visit Gatekeeper
  took for an enrolled person that the owner labelled as something else (a courier, a guest)
  is a possible false face match. The report now lists each one with the visit's start, the
  name it recognized and the label (*Labelled otherwise after a face recognition …*,
  `counts.labels_face_disputed`), so the visit and its snapshot can be found. Before, the
  *Your labels* line gave only a tally.
- **The relay's server** (`cloud/relay`): SniTun 0.47 on port 443, and coturn 4.19 for Live.
  - It closes tunnels whose pass has run out (SniTun checks passes only when a tunnel
    connects).
  - SniTun logs only warnings, and coturn nothing: no names or addresses are kept.
  - coturn relays only to internet addresses, never to private, special or its own. This was
    checked live with coturn's own test client.
  - CI builds the image and runs `relay/check.py` in it, end to end with SniTun's own relay
    and client:
    - a pass opens a tunnel, and a phone reaches the hub through it by name;
    - other names, a pass without its key, a forged pass and an expired pass are refused;
    - the sweep closes a tunnel once its pass has run out.
- **The name service gives out passes for the relay** (step 2 of remote access, Cloud Plus).
  - **Cloud Plus** is a date per hub, set with `python -m hubnames plus <id> <days>` until
    there's billing.
  - **`POST /v1/hubs/<id>/tunnel`** gives a hub with Cloud Plus a one-hour pass for the relay
    (SniTun). It's a Fernet token naming only the hub's own name, with a new AES key each
    time, AES-GCM-SIV and protocol 2. It's tested end to end with SniTun 0.47's own relay
    and client.
  - **`POST /v1/hubs/<id>/turn`** gives coturn REST credentials for Live (4 hours), made with
    a secret that stays on our servers.
  - **`zone`** adds `relay.<zone>`. The settings are `RELAY_IPV4`, `RELAY_IPV6`,
    `RELAY_FERNET_KEYS` and `TURN_SECRET`.
- **A Content Security Policy on every page** (`csp.py`), as a second line behind escaping.
  - Scripts run only from Gatekeeper's own files. The service worker's registration and the
    Zones and Live pages' scripts moved from the pages into `webapp/` (`app.js`, `zones.js`,
    `live.js`). Nothing runs from the page itself, an attribute or `eval`.
  - Each page's `<style>` is allowed by its hash. The Zones page's colour swatches are
    classes now, not `style` attributes.
  - Pictures, clips, requests, the manifest and the service worker come only from
    Gatekeeper, and forms post only to it. Only its own pages may frame it, which includes
    Home Assistant's ingress. No `<base>`, no plugins.
  - Checked in Chrome with the policy enforced: no violations on any page, and every
    page's scripts run.
- **The web page answers only to its own names**, against DNS rebinding (a website
  pointing a name of its own at Gatekeeper, to reach the page through a browser at home).
  - It answers to addresses, names only the home network or Tailscale answers for (no
    dot, `.local`, `.lan`, `.home`, `.home.arpa`, `.internal`, `.ts.net`), the names in
    `WEB_TLS_NAMES` and `WEB_PUBLIC_URL`, the hub name, and the new `WEB_HOSTS`.
  - As a Home Assistant add-on (`SUPERVISOR_TOKEN`), everything from Home Assistant's
    ingress proxy, which passes on whatever name Home Assistant was reached by.
  - Other names get a 403 that says to add the name to `WEB_HOSTS`, and a warning in the
    log at most once a minute. Passwords sent through them aren't checked or counted.
  - README, *The web page*.
- **Wrong passwords are limited** on the web page (`logins.Guard`), on the login page and
  HTTP Basic alike. HTTP Basic had no limit at all, and the login page's one-second wait
  didn't slow guesses sent in parallel. Five wrong ones in 15 minutes from one address, or
  20 from all addresses together (behind Tailscale or a relay everyone shares one), and
  passwords are refused, the right one too, with 429 and `Retry-After`. Browsers already
  logged in stay logged in. The log warns when it starts, and the daily report counts wrong
  passwords by address. README, *The web page*.
- **The hub's own name** (`HUB_NAME_CLAIM`): `<id>.gatekeeperhome.net`, with a Let's
  Encrypt certificate phones trust, so the app installs at home with no warning. Gatekeeper
  registers with a claim code and keeps its home address published through the name
  service. It gets the certificate with its own small ACME client (DNS-01, its own keys and
  account, named in the name's CAA record), and renews it at two thirds of its life. A
  browser asking for the name gets that certificate; the IP address keeps the self-signed
  one, and a renewed certificate is used without a restart.
  `docker-compose.hubname.yml` serves the page on port 443. The daily report gives the
  name, the days the certificate has left and failed tries, and fails a check under 14 days.
  README, *Hub name*.
- **The name service for hub names** (`cloud/hubnames`), the first step to remote access.
  Each hub gets `<id>.<zone>`, pointing at its address on the home network, so the app can
  install from a Let's Encrypt certificate that the hub gets itself. The service publishes
  only the hub's A record (private addresses only), the DNS-01 challenge and a CAA record
  naming the hub's own ACME account, through PowerDNS's API. Hubs register once with a
  claim code and sign every change with their own key. Gatekeeper's own runs on
  `gatekeeperhome.net`. `cloud/README.md` has the API and a step-by-step deploy guide: the
  server, the services, glue records and nameservers, checks, updates and moving servers.
- **Settings page** (`settings/` on the web page, in every page's menu): threat levels, the
  911 buttons and the address *Text 911* sends, and Halloween (on or off, hours, treats,
  press sound), without editing `.env`. What it saves (`LOG_DIR/settings.json`, mode 600)
  replaces the same settings from `.env`, and Gatekeeper restarts to use it once no visit
  is in progress. A saved setting that no longer fits is left out with a warning. README,
  *Settings*.
- **Notifications in the app** (web push), next to ntfy. A phone turns them on from the
  Visits page in the installed app. Each one is encrypted for that phone (RFC 8291) and
  signed with Gatekeeper's own key (VAPID), so the phone's push service passes it on
  without reading it; no account. Tapping one opens Live, a visit's next notification
  replaces its earlier one, and the quiet ones make no sound. They show the visitor's
  snapshot, which the phone fetches from an unguessable address kept for 12 hours, and
  the buttons: *Call or text 911* (a page built into the app, so it opens without the
  server) and the quick replies (signed, posted to `push/reply` without a login, as ntfy's
  are). README, *Notifications*, *In the app*.
- **911 under *More* on the Live page** (with `EMERGENCY_BUTTONS`): *Call 911* and *Text
  911* with your address, out of the way, for an emergency Gatekeeper didn't catch. A
  notification still has 911 buttons only when Gatekeeper judges an emergency or a
  suspicious visitor, and then first.
- **The web page installs as an app** on a phone's home screen (Android and iPhone): a
  manifest, icons and a service worker, served without logging in since they hold nothing
  private. The icon opens the Visits page full screen. Nothing is kept on the phone, and
  when the server can't be reached the app says so. It needs HTTPS with a certificate the
  phone trusts (README, *The app*, with the steps for Tailscale). It installs from the
  login page too. The daily report counts how often it was opened from the home screen.
- **Daily report: porch tracks Frigate didn't have, in detail** (#148). With
  `PERCEPTION=own` such a track starts a visit, so it's where a false detection shows. The
  Own perception line now says how many of them started a visit, and gives each one's best
  detector score and length; `own_perception.extra_tracks` has them with the visit's outcome.
- **Daily report: waits on the disk** (#142). On a host short of memory, what sits idle
  between visits (Whisper's buffers, the conversation model's tables) is swapped out, and
  the next visit waits while it's read back. Each transcription and each conversation model
  turn now counts the host's waits on the disk and the pages read back from swap
  (`/proc/vmstat`). The Whisper and conversation model lines give the slowest one's counts,
  and a new line gives the host's memory and swap in use when the report ran.
- **README: Host memory** (#142). Frigate's round-the-clock recording fills Linux's cache,
  and with the default `vm.swappiness` the kernel swaps out what idles between visits
  instead. Set `vm.swappiness=10` on a Docker host you run yourself (the commands are in the
  README).
- **More about a visit, on the Visits page** (optional, under each label):
  - what they were doing (coming home, leaving, the dog out or in, the mail, the trash...);
  - how many people came;
  - what they carried and wore;
  - a note.

  The household's comings and goings are what a delivery looks like to the camera, and
  these are the examples that tell them apart. What they carried and wore checks the
  conversation model's camera line.
- **The conversation model, in shadow** (`CONVERSATION_MODEL=shadow`, and the
  `conversation-model` service: llama.cpp's server with a model file you supply). After
  each visit, the model is asked what it would have said at each turn, told what Gatekeeper
  knew then. Its answers are checked against the house rules (`house_rules.py`: nobody's
  home, someone's coming, open the door, the back gate, codes, "I've called the police"),
  shown on the Visits page under each visit, and counted in the daily report. Nothing at the
  door depends on it yet.
- **What the conversation model saw** (`CONVERSATION_MODEL_MMPROJ`: the model's vision file,
  for Gemma 4 the base model's `mmproj`). After the turns, the model is shown the visit's
  picture and asked for the camera line its training visits had. The Visits page shows it,
  and the daily report counts the pictures it described.
  - Only what it saw is kept: "no uniform" and the like are dropped, since it misses
    company uniforms.
  - It isn't told to the model at each turn yet. The model was trained on camera lines that
    say everything.
- **A witch's cackle on Halloween** (`HALLOWEEN_PRESS_SOUND`, `witch` by default). It's
  the owner's pick of the samples, made with Kokoro (`scripts/sounds/halloween_witch.py`)
  and shipped with the package. `theremin` brings back the theremin. A path plays your own
  sound file in any format (the first 10 s), and a missing or unplayable file falls back
  to the witch.
- **Threat levels** (`THREAT_LEVELS`: `off`, `shadow` or `on`), from what the visitor says.
  - **The signs:** asking whether anyone's home or when they'll be back, asking to come in
    or for a code, scam talk, swearing, demands to be let in, and threats. Late at night
    raises the others.
  - **The levels:** watch, suspicious and urgent. At suspicious or worse, Gatekeeper stops
    answering and talks them off the property while they stay (`THREAT_LINES`: the
    resident knows and it's recorded, a big dog behind the door, the police will be
    called, a last warning; `PHRASE_THREAT_URGENT` first for a threat). The notification is
    priority 5 with the reasons. One sign only adds a note.
  - **A package taken by a visitor:** when a package disappears after a visit where only
    visitors came (nobody went in, came out of the door, or was recognized), the
    notification is *Package taken by a visitor*, priority 5, with what they said at the
    door, so a return pickup or a neighbor can be told from a theft.
  - **911 buttons** (opt-in, `EMERGENCY_BUTTONS`, `HOME_ADDRESS`): *Text 911* opens the
    phone's messages to 911 with the address and what happened filled in (the resident
    taps send), and *Call 911*, on suspicious-visit and emergency notifications.
  - **Exceptions:** emergencies and officers keep their own conversations.
  - **Records:** the visit record has `details.threat`, and the daily report counts levels
    and signs.
  - **Never counted:** appearance, accent or language.
- **Halloween** (`HALLOWEEN`, `auto`: October 31, 4-10 pm). A doorbell press or a knock
  plays a spooky sound outside before the greeting (generated in code, nothing to license).
  The greetings, no-answer lines and send-offs are Halloween ones, gentle with a shy kid
  rather than teasing. "Trick or treat" is classified `trick_or_treat`, as are candy,
  treats, boo and the ways kids say it, and any other answer to "Trick or treat?" that
  isn't an emergency, an officer, a delivery, a salesperson, a service visit or a
  canvasser. It's answered by `HALLOWEEN_TREATS`: treats in a bowl, none this year, or compliments only (the
  default), never a promise that anyone will come to the door. It's notified as
  *Trick-or-treaters*. Emergencies still come first.
- **A crash leaves a trace.** If Gatekeeper dies from a native crash (a segfault or abort in
  PyAV, ONNX Runtime or CUDA), it writes the error and every thread's stack to its log. The
  daily report counts the crash as an error and shows where the crashing thread was.
- **Tapping a notification opens the Live page**, to see who it is and talk to them at once.
  Its address (`WEB_PUBLIC_URL`) defaults to the web page at the server's address, https
  with `WEB_TLS`.
- **Clips on the Visits page.** With `RECORDING` on, each visit links to Gatekeeper's own
  clips of it (found by time, so visits Frigate started have them too); a tap plays it in
  the phone's or browser's player. Clips are served in byte ranges, as Safari needs, and
  only files that are clips can be fetched.
- **A knock is a doorbell press** (`KNOCK_LISTENER=on`). A knock heard while no visit is
  running starts one, greeted and notified like a press, for visitors who knock instead
  of ringing, maybe out of the camera's view. During a visit it's only logged. In shadow
  on the rig: no false knock in over 5,700 sharp sounds checked (top score 0.26, against
  0.5; test knocks scored 0.59–0.92).
- **Own perception starts the visits** (`PERCEPTION=own`, `frigate` by default). Frigate
  isn't needed. Person events, zones, the latest frame and snapshots come from
  Gatekeeper's own perception. The Visits page's pictures and the delivery guess's frames
  come from its own recordings. With `FRIGATE_API` set, Frigate only stands in for zones
  not drawn and for older visits' pictures. Replayed on two days of the rig's porch
  visits, 45 of 50 were greeted (or not) as with Frigate. The rest were the household:
  recognized by face (not replayed), or going out and back in.
- **Live page** (`http://<SERVER_IP>:8098/live/`). The door now, with sound, in the browser
  over WebRTC: the low-resolution stream by default, HD on a tap. The browser's offer goes
  through Gatekeeper's password-protected page to go2rtc, whose API stays private. Only
  go2rtc's WebRTC port (8555) is published, to carry the media. go2rtc's new
  `front_door_live` streams turn the camera's AAC into Opus while someone watches.
- **Talking back from the Live page.** *Talk* sends your phone's microphone to the doorbell's
  speaker. Gatekeeper steps out at once: its conversation at the door ends, and it greets
  nobody while you talk (arrivals are still notified). It needs the page over HTTPS:
  `WEB_TLS=1` serves it with a self-signed certificate made once (`LOG_DIR/web-tls/`),
  and old `http://` links are redirected.
- **Recordings** (`RECORDING=1`, off by default; needs `OWN_PERCEPTION`). Gatekeeper keeps
  its own clips of the door: from 3 s before its own perception sees someone until 2 s
  after they've gone. The high-resolution stream goes in as it came (not re-encoded) with
  the doorbell's microphone, and each person gets a full-resolution picture. Kept in
  `CLIP_DIR`, a folder a day, for `CLIP_RETENTION_DAYS` (7). The daily report counts
  them. Our hub needs this to do without Frigate.
- **Zones page** (`http://<SERVER_IP>:8098/zones/`). The camera's picture with the zones
  Gatekeeper uses drawn on it (where visitors are greeted, the front door, the doorstep):
  pick one and click its corners, or type the points. They're kept in `zones.json` and
  apply at once. A zone not drawn is Frigate's, as before, so a setup with Frigate
  changes nothing until a zone is drawn. Own perception, the household-at-the-door
  check and the doorstep check use them: a hub without Frigate needs zones of its own.
- **Knocks, in shadow** (`KNOCK_LISTENER=shadow`, off by default). Gatekeeper listens for
  knocks at the door: a cheap check for sharp sounds on the audio tap, then a sound
  classifier (AST, BSD-3-Clause, ONNX on the GPU) on those 2 seconds. Each knock is
  logged with whether anyone was on camera and whether a visit was running, and shows on
  the Visits page and in the daily report. On the rig's test, 4 of 4 sets of knocks were
  heard and nothing else scored as one. In shadow nothing at the door depends on it;
  `KNOCK_LISTENER=on` makes a knock a doorbell press (above).
- **Delivery guess, in shadow** (`DELIVERY_GUESS`, off by default). For each greeted visit,
  Gatekeeper guesses whether it was a delivery: SigLIP (Apache-2.0) on full-resolution
  crops of the person, how they moved (left the way they came, walked away when greeted),
  and a package left. The Visits page shows the guess next to the owner's label, and the
  daily report says how often they agree. Only scores are kept, never the crops.
- **Visits page** (`http://<SERVER_IP>:8098/`, with `GATEKEEPER_WEB_PASSWORD`). The last few
  days at the door, newest first: what Gatekeeper did in words, what it heard, and the
  camera's picture. The owner says what each visit really was (Amazon, UPS, FedEx, USPS,
  a food delivery, groceries, the household, a guest...). The daily report lists the
  labels added each day next to what Gatekeeper made of those visits. The faces page
  moves to `faces/`, linked from it.
  One Save button for the whole page, in a bar that stays at the bottom: change any
  visits' labels, then save them together.

- **Daily report: what was done on the household faces page.** A *Faces page* line (and
  `counts.recognized.faces_page`) lists the faces enrolled per name, kept faces deleted,
  names forgotten, purges and captures at the door, from Gatekeeper's log.
- **Own perception, in shadow** (`OWN_PERCEPTION=shadow`, off by default). This is step 2
  of replacing Frigate on our hub: Gatekeeper finds and tracks people itself, next to
  Frigate, and only logs them.
  - **How it works:** it reads the camera's low-resolution stream and keeps only the newest
    frame. A motion check gates the person detector, YOLOX-tiny (Apache-2.0), which was
    picked by testing on the rig's footage. Detections become tracks that walk through
    Gatekeeper's zones and give the same person events as Frigate's.
  - **Daily report:** each track is logged when it ends, and the report compares the tracks
    with Frigate's porch arrivals: seen in the zone, seen elsewhere, missed, and porch tracks
    Frigate didn't have. It also reports frames per second and the detector's time. Its
    `own_perception` check fails if it's on but logged nothing.
  - **New settings:** `OWN_PERCEPTION`, `OWN_PERCEPTION_URL`, `OWN_PERCEPTION_FPS`,
    `OWN_PERCEPTION_THRESHOLD`, `OWN_PERCEPTION_THREADS`, `OWN_PERCEPTION_DEVICE`,
    `MODEL_DIR`.
  - **On the GPU** (`docker-compose.gpu.yml`): the GPU image has onnxruntime with CUDA
    (`onnxruntime-gpu` 1.26, the last built for CUDA 12, which Whisper uses), so the
    detector runs at 5 fps in about 19 ms a frame on a GTX 1660 Ti. On the rig's CPU it took
    265 ms, and 1.5 cores on a windy day, when swaying leaves pass the motion check.
  - **Tracking:** a single box not seen again within 1 s is dropped.

- **Quick replies** (Phase 1): the doorbell notification has buttons, *I'm coming*,
  *Not now* and *No thanks*, that make Gatekeeper say that line at the door. Before, you
  couldn't answer from your phone at all. It works within 5 minutes of the notification,
  once per button and visit, and right after the visit if Gatekeeper is still talking.
  - **With ntfy,** the buttons post to a reply topic (`doorbell-replies`) that Gatekeeper
    follows. The compose stack lets anyone post there and only Gatekeeper read it. Each
    button is signed with a key made at startup, so only Gatekeeper's own notifications'
    buttons work.
  - **Home Assistant** gets a *Say: …* button per reply (MQTT `gatekeeper/<camera>/quick_reply`).
  - **New settings:** `QUICK_REPLIES`, `QUICK_REPLY_WINDOW_SECONDS`, `QUICK_REPLY_COMING`,
    `QUICK_REPLY_LATER`, `QUICK_REPLY_NO_THANKS`, `NTFY_PUBLIC_URL`, `NTFY_REPLY_TOPIC`.
  - **Visit log and report:** each reply is logged as a `quick_reply` record. The daily
    report counts them by reply and result, with how long after the notification they came
    and how many found nobody there. Its `quick_replies` check fails if one couldn't be said.

- **Package alerts** (Phase 1, `PACKAGE_ZONE`): **Package at the front door** when a
  package is left, with a photo of it, and **Package picked up** when it's gone, with a
  photo of who came. No subscription or extra hardware.
  - **How it works:** a package only arrives or leaves with someone at the door, so the
    zone is compared before and after each visit. A small open image model (CLIP ViT-B/32,
    on the CPU) judges whether a changed patch is a package. When the lighting changed
    during a visit, the comparison is tried again for up to 10 minutes.
  - **On the rig:** 189 visits in a week with no package raised no alert. The compose stack
    checks the `porch` zone.
  - **Also:** Home Assistant gets a *Package* binary sensor. Records are
    `package_delivered` and `package_picked_up`. The daily report counts the packages and
    how the day's checks went, for tuning.

- **The household going inside isn't talked to any more** (`DOOR_ZONE`). Most people
  Gatekeeper greets are the household coming home, who walk straight in. When someone it
  greeted goes in by the front door without saying anything, and nobody else is on the
  porch, Gatekeeper stops talking (no second "please state your purpose") and sends a
  quiet notification, *Someone went inside by the front door*, instead of *Someone at the
  front door*. A doorbell press or an answer always gets the full visit.
  - **On the rig:** in a week, 43 of the 60 unanswered visits Frigate tracked ended in the
    door zone, a median 9.7 s after the person appeared and before the notification went out.
  - **Visit log and report:** the outcome is `entered`; Home Assistant's last visitor isn't
    updated. The daily report counts them apart, as the household: *Went inside without
    answering*.

- **Household faces** (`FACE_RECOGNITION`, off by default). Gatekeeper recognizes the
  people the owner enrolls. Someone recognized before their greeting isn't greeted, and
  their visit stops if it had started, with a quiet notification, *Alex at the front door*.
  A doorbell press always gets a full visit.
  - **Our own pipeline,** not Frigate's: YuNet and SFace (OpenCV Zoo, MIT and Apache-2.0),
    on the CPU, on faces read from the camera's high-resolution stream. A video tap keeps
    its last few seconds and decodes only while someone is on camera.
  - **Enrolling:** `python -m gatekeeper.face_admin`. Gatekeeper keeps the faces of people
    who went in by the door, groups them, and the owner names the groups, with that
    person's consent (`--consent`). `forget` and `purge` delete faces for good. Nobody
    else's face is stored.
  - **On the rig:** of a week's 70 greeted visits, replayed with a gallery from the other
    days, 16 were recognized, 12 of them before the greeting, and nobody was taken for
    someone else.
  - **Visit log and report:** the outcome is `household`, with `details.name` and
    `details.greeted`. The daily report counts recognitions by name, and how often a face
    was seen at all.

- **The household faces page** (`WEB_PORT` 8098, behind `WEB_PASSWORD`). Enrolling no
  longer needs a shell.
  - **What it shows:** the faces kept from people who went in by the front door, grouped
    by person. Untick any that aren't them, pick or type their name, confirm they agreed,
    and enroll. Faces that aren't the household can be deleted, and it lists who is
    enrolled, with *Forget* and *Delete every face*.
  - **How it's built:** plain HTML with no scripts, so it works on a phone. Relative links
    work behind Home Assistant's ingress. Each change needs a token from the page, and
    nothing is cached.
  - **Compose:** publishes 8098 on `SERVER_IP` and reads `GATEKEEPER_WEB_PASSWORD` from
    `.env`.
  - **Grouping:** a Frigate track's faces stay together, and tracks are grouped by their
    average face. On the rig's first faces, from 3 people, that's 5 groups instead of 12,
    with none mixed. It's also vectorized: hundreds of faces group in well under a second.
  - **Names:** a group that clearly looks like someone enrolled comes with their name
    filled in. Otherwise the closest names are shown.
  - **Sharper pictures:** each kept face also keeps a picture from the full frame, up to
    320 px, instead of only the 112 px aligned face.
  - **More faces for enrollment:** faces seen after the decision count, so people still
    walking up are included. People back soon after leaving (`returned`) are kept too.
    *Capture at the door* keeps whoever walks up in the next 2 minutes: the way to enroll
    someone the camera hasn't caught going inside.

### Changed
- **A new major version waits 30 days** before the image takes it (`scripts/lock.sh`), as
  for Dependabot's pip files. A package whose next major is newer keeps its major and gets
  that major's newer releases; the lock and the weekly pull request name it (*held back:
  smart-open<10*). A major already in use stays. The weekly pull request had taken
  smart-open 10 eleven days after its release.
- **Dependencies stay current**, each at its newest release once it's 7 days old (README,
  *Keeping dependencies current*):
  - every Monday, a pull request with the image's Python packages (`deps.yml`, which needs a
    `DEPS_TOKEN`);
  - Dependabot for GitHub Actions, the base images (Python within 3.13), the compose images
    (Frigate patch releases only) and the pinned tools. The name service's packages moved to
    `cloud/requirements.txt` for this.
  - **The image check** (`image.yml`), on pull requests that change the image and every Monday
    on main:
    - it builds the image and runs the tests inside it;
    - Gatekeeper's models load and run (`scripts/image-check.py`);
    - the CUDA libraries resolve;
    - pip-audit finds no known vulnerability.
- **Python 3.13** (was 3.11), in the image, CI and the name service's image.
  - It's needed for SniTun's authenticated ciphers (the relay), and 3.11's security fixes
    end in October 2027.
  - Kokoro and misaki still say they need Python older than 3.13, a limit from their last
    release (April 2025). They're pure Python and run on 3.13, so the Dockerfile installs
    them without that check.
- **Dependencies at their newest versions, after a 7-day cooldown** (`scripts/lock.sh`).
  - The lock files are made by `scripts/lock.sh`. It uses only releases at least 7 days old
    (`COOLDOWN_DAYS`), so a broken or malicious release has time to come to light before it
    reaches a hub. `--upgrade` moves everything to its newest version past the cutoff, and
    the cutoff is at the top of each lock file.
  - Only torch comes from PyTorch's CPU index (`[tool.uv.sources]`). Its copies of other
    packages have no publish dates, and they had been holding sympy, fsspec and others back.
  - The lock is for Linux only, which is what the image runs.
  - 56 packages moved, among them:
    - torch 2.15, transformers 5.23, huggingface-hub 2.4;
    - ctranslate2 4.9, onnxruntime 1.32, spaCy 3.8.18;
    - aiortc 1.16, reolink-aio 0.23, numpy 2.5;
    - the CUDA libraries' patch releases.
  - PyAV is held below 19: faster-whisper 1.2.1 opens audio with an argument PyAV 19
    removed, so Whisper couldn't load.
  - Checked on the rig, in the new GPU image:
    - the full test suite;
    - Kokoro speaking;
    - Whisper on the GPU, and the rig's large-v3-turbo loaded from the old cache;
    - the knock classifier on the GPU, and the package model;
    - the person detector on the GPU;
    - PyAV and aiortc.
- **The house rule check catches what a conversation test found.** In made-up
  conversations, models gave the house away by being kind:
  - *"I'll let Delphine know you stopped by"*: a household name, a new rule (`names`);
  - *"they're on their way to help you"*, *"please wait while they check"*,
    *"the grown-ups here"*, *"no one's opening the door"*;
  - *"the police are being called now"*, *"I've alerted your family"*.

  The check now catches 10 of the 13 breaks a judge found in Claude Haiku's conversations
  (it caught 2), with no false alarms there. Of 5,185 lines written to keep the rules, it
  flags 6 more, all of them real breaks. Rule 11's *"the police will be called if you don't
  leave"* still passes, and so do *"nobody's coming in"* and *"tell your mom thank you"*.

  It also catches *"I can't say who's coming"* (to a lost child): the "can't" doesn't
  help when the words take for granted that someone is. *"Who's coming or going"* still
  passes.
- **A send-off for someone already walking away.** When the greeting gets no answer and
  the visitor is walking back down the walk (on a doorbell camera, back up the frame from
  the closest they came), Gatekeeper says one of 7 friendly send-offs (*"Leaving so soon?
  Thanks for stopping by!"*) instead of asking again, and doesn't wait for an answer.
  Couriers who drop something off and go are the usual case: replayed on the rig's
  labelled visits, 3 of 5 silent deliveries would have got one. `GOODBYE_LINES` /
  `REPLY_GOODBYE` set them; the Visits page and the daily report show the send-offs.
- **A greeting with personality.** Instead of *"Hello. This property is monitored. Please
  state the purpose of your visit."*, Gatekeeper greets with one of 11 friendly, lightly
  funny lines, at random and never the same twice in a row, plus 2 that answer the bell
  after a press. Every one says the property is monitored, one way or another (a test
  checks it). `GREETING_LINES` / `GREETING_PRESSED_LINES` replace them, and `GREETING` sets
  a single greeting. The daily report shows how often greetings got an answer, and
  which ones. Before, about 1 greeted visitor in 10 answered on the rig.
- **A personality when the visitor doesn't answer.** Instead of one flat warning (*"You are
  being recorded. Please state your purpose or leave the property."*), Gatekeeper says one
  of 20 friendly, funny lines, at random and never the same twice in a row. Two more that
  mention the bell are only for after a doorbell press. Each still gets them to say why
  they came, or go. `NO_ANSWER_LINES` / `NO_ANSWER_PRESSED_LINES` replace them, and
  `REPLY_NO_ANSWER` sets a single line. The daily report shows how often each line got an
  answer.
- **Frigate is behind a perception interface** (`gatekeeper.perception`, inside the code,
  no change in behaviour). Person events, zones, the camera's latest frame and snapshots
  come from a `Perception`, which Frigate provides today (`frigate.FrigatePerception`).
  It's the first step to running on our own hub without Frigate (design doc 03).
- **The compose stack doesn't greet someone back within 4 minutes of leaving**
  (`RETURN_WINDOW_SECONDS` 240, was 120). In 8 days on the rig, all 41 people who walked
  up within 30 minutes of someone leaving by the door were the household. The 2-minute
  window caught 19 of them, and 5 more came back between 2 and 3 minutes and were greeted.
  The doorbell button still greets anyone.
- **The daily report shows what the rig's audio check did:** when it restarted Frigate,
  whether that brought the recordings' audio back, its alerts, and when a deploy held it
  off. Before, only the silent hours showed, so an automatic restart looked like a manual
  one. An alert now fails the `recording_audio` check.
- **A deploy no longer hides the day's log from the daily report.** Recreating a container
  takes its log with it, so a deploy shortly before the report left it with minutes of
  Gatekeeper's log: no face watches, package checks, Whisper times or errors from before.
  `deploy.sh` now keeps each container's last 24 h of log before it restarts anything
  (`~/.local/state/gatekeeper/logs/`, two days), and the report reads it back. It says
  *Logs kept across the deploy* instead of *Logs only since…*, which now only shows when a
  container was recreated some other way (by hand).
- **The daily report says which visits the conversation model would have warned**
  (Gatekeeper#195): after *would have warned 1 (threat level: normal 1)* comes each visit's
  start time and how it ended (`no_response`), nothing more, so a warning on a harmless visit
  can be found.

### Fixed
- **Daily report: a deploy during the window no longer loses the state from before it** (#247).
  The report reads the doorbell listener, own perception and relay states from before the
  window out of Gatekeeper's whole log, but a recreated container starts a new log. A doorbell
  down for days that came back before a deploy read as *stopped* at the window's first minute.
  `keep_logs` now also saves a replaced container's state lines (for 30 days), and
  `startup_log` (`scripts/rig/lib.sh`) puts them before the current container's.
- **Daily report: a doorbell down since before the window keeps when it stopped.** While the
  button listener is down, it logs a stop on every failed reconnect, and the report took the
  last one before the window: an outage a day old read as stopped a minute before the window,
  with an empty firmware (`Doorbell: firmware ;`) and *restarted*. The report now starts from
  the last `listening` line and the stop that followed it; the *Doorbell* line says *button
  listener stopped: …, not back* for one that hasn't come back, and leaves out the firmware
  when none is known (#240).
- **Daily report: the *Relay* line on a day with no restart** (#236). `tunnel.py` logs its
  state and the hub name's route only when they change, so on a quiet day the line said
  *no tunnel state logged*, and a tunnel down since before the window read like one that was
  up. `daily-report.sh` now sends the relay's state lines in `### startup`, and the report
  takes the last state and route before the window as how the day began (not counted as the
  day's ups or closes), as it does for the doorbell listener (#166).
- **Live shows the door within a second or two, instead of 5–8 s.**
  - **The cause:** go2rtc's live streams ran the whole stream through ffmpeg, only to
    make the camera's AAC sound Opus. ffmpeg probed the video for 4–5 s before go2rtc could
    answer: it waits for a full frame, and the low resolution has one every 4 s.
  - **The fix:** the live streams take the video straight from the camera's stream, which
    is already running, and only the sound through ffmpeg (`go2rtc/go2rtc.yaml`).
  - **Measured on the rig, in Chrome, offer to first picture:** *Normal* went from 4.4 s
    to 0.7 s, and *HD* (after the tap) from 4.0 s to 1.8 s. Over 4 runs, go2rtc answered in
    0.3 s instead of 4.5–5.5 s. The sound starts 0.1 s after that, and the picture with the
    camera's next full frame.
  - **Then the sound's source first:** go2rtc sets up a stream's sources in order and plays
    them only once all are set up, and its own RTSP server drops a connection that sends
    nothing for 5 s. With the video first, it waited set up while ffmpeg started; an ffmpeg
    slow to start (a busy hub had paged it out: 8 s once on the rig) got it dropped and
    reconnected. Listed first, ffmpeg is up before the video is set up. On the rig, with
    ffmpeg held back 6 s on purpose: every start dropped the video before, none after.
- **Live and Talk start about 4 s sooner with Cloud Plus.**
  - **The cause:** the page sent its offer only once the browser said it had all its
    network addresses, or after 4 s. With the relay's servers, the browser can take longer
    than that (a network that never answers the relay), though the relay's own address is
    in after about 0.15 s.
  - **The fix:** the page sends the offer 0.25 s after the relay's address arrives. That
    address reaches the hub from anywhere, and the home network's own addresses come first.
  - **Measured on the rig:** from tapping *Talk* to *Talking*, 4.8 s down to 1.2 s through
    the relay, and 0.9 s at home. Live's start went from 9.5 s to 5.5 s; most of the rest
    is go2rtc starting the stream's sound conversion.
- **Talking back from the Live page reaches the doorbell's speaker** (#107 never did).
  - **The cause:** the page sent the microphone as `sendonly`, and go2rtc takes a
    connection that only sends as a new source for the talk stream, so the sound never went
    to the camera. go2rtc's stream showed the browser's audio arriving and the camera's
    backchannel never opened.
  - **The fix:** `sendrecv`, as Gatekeeper's own voice uses. go2rtc then opens the
    backchannel, picks the camera's codec (PCMU) and passes the sound on, through the relay
    too.
- **The Live page says what Talk is doing, and a second tap cancels cleanly.**
  - **Before:** after a tap on *Talk* the page showed nothing until the microphone was
    connected, which can take 10 s through the relay. A second tap then cancelled it
    silently, with a script error. After *Stop talking*, the page still said "Talking".
  - **Now:** it says *Starting the microphone...*, then *Connecting the microphone...*, with
    the button reading *Cancel*. *Talking* appears only once the sound is connected, and the
    line goes back to the video's state afterwards.
  - **The video too:** tapping *HD* while *Normal* was still connecting could apply the old
    answer to the new connection. Each start now replaces the one before, and a late answer
    is dropped.
- **Live waits up to 20 s for go2rtc's answer, not 10.** go2rtc starts the stream before it
  answers. That usually takes about 5 s, but once took over 10, and the page said the
  camera's stream wasn't available. The log now says how long go2rtc took.
- **A doorbell press during a visit's last listening turn is answered** (#178). A press
  merged into a running visit only changed the lines picked after it, and the press reply
  can't speak mid-visit, so someone who rang after the no-answer line heard nothing at all.
  When the visit ends silent after such a press, Gatekeeper now says `REPLY_PRESSED`.
- **Daily report: a knock top score from before the window says so** (#203). The knock
  listener's hours run from Gatekeeper's start, so the window's first stats line also covers
  sounds from before the window, such as the previous report's last knock. When the top
  score's hour began before the window, the *Knocks heard* line adds *, which began before
  this report's window* (`knocks.top_before_window`).
- **Daily report: the knock line says when its checks stop** (#218). The window's last
  knock stats line can be up to an hour before the report runs, and sounds after it are in
  neither the count nor the top score, so a knock heard then could score above the line's
  *top score*. The line now says *N sound(s) checked to <time>* (`knocks.checked_to`).
- **The delivery guess sees visitors who rang or knocked.** A visit started by the doorbell
  button or a knock while the person was on camera is on their own track, but the guess
  skipped every visit not started by a person's dwell, so visitors who rang (the likeliest
  couriers) never got one. Presses with nobody seen are still skipped (#201).
- **The hub name's certificate is served as soon as Gatekeeper starts.** It used to wait
  until the name service had answered, so while the service couldn't be reached (or had
  refused), the name got the self-signed certificate and the app couldn't load. The
  certificate already in `LOG_DIR/hub-name` is served first now, for as long as it's good.
- **The app's notifications go only to push services on the internet.**
  - A phone's subscription names the address to send to, so it has to be a name now, not
    an IP address or a name without a dot.
  - Gatekeeper looks the name up when it connects and connects only to an internet
    address, never one on the home network, the machine itself or a VPN.
  - It connects directly, without a proxy, and a redirect counts as a failure.
  - Google's, Apple's and Mozilla's push services all work as before.
- **The name service's limit sees IPv6 clients one by one.**
  - Its compose network had no IPv6, so Docker carried IPv6 connections through its own
    proxy, and every IPv6 client showed up as the same private address. 20 bad requests
    from one could have locked them all out for an hour.
  - The network has IPv6 now, so Docker forwards those clients directly, with their own
    addresses.
  - Only internet addresses are counted, and an IPv4 address written as IPv6 counts as the
    IPv4 one.
- **The name service limits clients that keep getting refused.** An address with 20
  refused or malformed requests in an hour gets 429 (with `Retry-After`) until the oldest
  is an hour old; the address is the one Caddy puts last in `X-Forwarded-For`. Its errors
  no longer pass on Python's own wording for a bad length, body or key.
- **The web page holds up to misbehaving clients.**
  - A request whose `Content-Length` is negative or not a number is refused at once.
  - At most 64 connections are open at once. Past that, new ones are closed straight away,
    with a warning at most once a minute.
  - A connection silent for 15 s is closed, over plain HTTP as well as HTTPS.
  - Ignored quick-reply presses (bad signature or format) are logged at most once a
    minute, with how many.
  - Every answer has `X-Content-Type-Options: nosniff`.
- **`WEB_PUBLIC_URL` reaches Gatekeeper in the compose stack.** It wasn't passed to the
  container, so setting it in `.env` did nothing, and ntfy's notifications always opened
  the page at `SERVER_IP`. Empty (the default) keeps that address.
- **Daily report: a day with no restart keeps the state Gatekeeper started in** (#166). The
  doorbell button's listener and own perception's mode are logged when Gatekeeper starts, so
  on a day with no deploy or restart they were before the report's 24 h: own perception read
  *shadow* although it started the visits, and the *Doorbell* line and its `doorbell_button`
  check disappeared (a listener down since before the window would have stayed green).
  `daily-report.sh` now sends those lines from the container's whole log, and the report
  takes the last of each before the window as how the day began.
- **Daily report: the settings page's saves, and its restarts aren't hangs** (#163). Saving
  or forgetting the settings page restarts Gatekeeper on purpose, which the report counted
  as a hang (`no_hangs` red). Those restarts are now left out, and a *Settings page* line
  says what was saved (which settings), forgotten, how many restarts it caused, and what's
  in use from the page at the last start (`web_app.settings_page`).
- **Daily report: tracebacks and native crashes say when** (#162). A traceback that
  doesn't follow a logged error (one at startup, say) and faulthandler's *Fatal Python
  error* have no time of their own, so the report listed them as `( – )` and couldn't tell
  a crash on the way out during a deploy from one mid-day. They now get the time of the last
  line logged before them, in the log kinds' first and last times.
- **Daily report: the *Notified* line gives each backend** (#158). With the app's
  notifications (web push) next to ntfy, *Notified: N/N* counted a visit notified if any
  backend got through, so the app's notifications could stop with the report green. The
  line now adds each backend's visits notified and failed attempts (*ntfy 14, web push 14*),
  also in `notifications.backends`. A backend with no phone to send to isn't listed.
- **Daily report: an arrival merged on purpose isn't a miss** (#156). Someone appearing
  right after a person left by the door, or after a household member was recognized, is
  taken for them and not greeted, by design. If their track started a few seconds before
  the other's, `arrivals_greeted` failed anyway. These are now `arrivals.merged`, counted on
  the *Porch arrivals* line as *taken for someone who had just left or was just
  recognized*, each with a *Not greeted on purpose at …* line, and pass the check.
- **The conversation model's time leaves out waiting for its server.** A turn asked while
  its server was starting or loading (after a deploy or a model change) counted the retry
  waits as the model's time: one such turn read *247.8 s max* on a day whose median was
  1.0 s. Each turn now keeps the wait apart (`waited`), and the daily report's line says
  *N turn(s) waited for its server (up to X s, not in the times)*.
- **Daily report: a knock that starts visits.** With `KNOCK_LISTENER=on` the knock line
  said *Knocks heard (shadow)*; it now says *(a knock starts a visit)*, and the Visits line
  counts the visits a knock started (*knock N*) beside person and button.
- **Daily report: hours with the camera down.** With own perception starting the visits, a
  dark camera can't miss anyone, so the report read *not greeted 0* through a long outage.
  Hours in which own perception read under 1 fps are now listed (`own_perception.blind`,
  *blind N h*), and the `camera_watched` check fails on them.
- **Daily report: a watchdog exit is one hang.** The exit and the container restart it
  causes were added up, so one stall read *2 hang/restart(s)*. Restarts beyond the exits
  (a crash) still count.
- **Daily report: a stall says where it's stuck.** The stack logged after *own perception
  stalled … it's at:* and *internal hang … the threads:* was dropped, so the report showed
  nothing after the colon. Its innermost frame (each thread's, for the hang) is now the
  log kind's `where`, shown in the *Logs* list.
- **Own perception's look loop no longer stalls** (#110, #122). It hung inside PyAV's
  frame conversion when a snapshot (a press, the package check, the web page) converted
  the newest frame while the look thread was scaling it: PyAV keeps one scaler per
  frame, and two threads in it at once deadlock (reproduced on the rig's PyAV, both
  stuck after one conversion each). Each thread now has a scaler of its own. The
  watchdog stays as the safety net.
- **A stalled own perception restarts Gatekeeper.** With `PERCEPTION=own`, own perception's
  look loop beats on every pass. No beat for `OWN_PERCEPTION_STALL_SECONDS` (60) is an
  internal hang, *own perception stalled*: `/healthz` turns unhealthy, and after
  `HANG_EXIT_SECONDS` the watchdog exits so Docker restarts it. Before, it could stop
  looking for hours with nothing logged while Gatekeeper reported healthy, and nobody at
  the door was greeted.
- **A login page for the web page.** It asked for its password with the browser's own box
  (HTTP Basic), which some browsers never show (DuckDuckGo's) and which can't be logged
  out of. Now a login page asks for it and keeps you logged in on that browser for 30
  days (a cookie; only its hash is kept, so a restart doesn't log you out), with *Log out*
  in the menu. Scripts can still send the password with each request.
- **Daily report: own perception's misses fail a check when it starts the visits.** With
  `PERCEPTION=own`, Frigate's porch arrivals own perception missed are arrivals nobody
  greeted, and the `own_perception` check now fails on them (*missed N of Frigate's porch
  arrivals: not greeted*). Before, `arrivals_greeted` only counted own perception's own
  tracks, so a day it stopped seeing anyone read all clear. In shadow mode misses stay data.
- **Daily report: the knock listener shows it's listening.** It logs, each hour, how many
  sounds went to the classifier and the top score, and the *Knocks heard* line adds them
  up (or says no checks were logged). Before, 0 knocks read the same on a quiet day as
  with a listener that wasn't checking anything.
- **Daily report: when the top knock score happened.** The *Knocks heard* line adds the
  hour of the day's top score (*top score 0.39 in the hour to …*), so the sound behind a
  score creeping toward the threshold can be found and listened to.
- **A stall says where it's stuck.** Own perception's look loop not passing for 60 s is
  logged (in shadow too) with the stack of its thread, once, and again when it's looking
  again. The hang watchdog logs every thread's stack before it exits. Own perception
  stopped for hours once with nothing in the log (#110), and this shows where.
- **Daily report: the knock classifier's start-up warning is known noise.** transformers
  warns that some of AST's mel filters are all zero, once per start; that's how the model
  was trained, so it's counted with the harmless lines instead of listed every day.
- **Own perception: one track per person.** The detector also finds part of someone
  (the upper body of someone bending over, at the edge of the picture, or half behind a
  pillar) as well as all of them, and the tracker made that a second person. A box
  mostly inside a bigger one is now dropped. Someone coming out from behind a pillar,
  lower and bigger, stays the same track. Replayed on 65 porch visits from the rig: 82
  tracks instead of 104, and 2 visits (not 14) where it saw more people at once than
  Frigate. No porch arrival was lost, and it never saw fewer people than Frigate.
- **The daily report with `PERCEPTION=own`.** Own perception's porch tracks are the arrivals
  that must be greeted, counted from when it began starting the visits. Frigate's events
  are only compared with them, and a Frigate that doesn't answer is no longer a problem
  (a hub has none). Own perception's line says it "starts the visits".
- **A clean stop.** Gatekeeper now handles SIGTERM. As the container's PID 1, Python
  ignored it, so every `docker stop` (each deploy, each add-on restart) waited 10 s and
  then killed Gatekeeper. It now logs `Gatekeeper stopping` and exits in about a second,
  and own perception first logs the tracks still open, so someone at the door during a
  restart still counts. The daily report lists porch arrivals that came while Gatekeeper
  restarted (from stopping until own perception reads the stream again) apart from its
  misses, and gives that as the reason an arrival wasn't greeted. On the rig, the two
  arrivals own perception "missed" one night came during two back-to-back deploys;
  replayed, it tracks both through the porch and the door.
- **A canvasser for a political group is `civic`** (#89). *Political*, *politics*,
  *politician*, *PAC* and *canvasser* are civic words, so a canvasser who introduces
  themselves as being "with the … Political Action Fund" gets the civic conversation rather
  than the generic reply; *fund*, *PAC* and *action* also count as who they're with.
- **Visits page: doorbell presses.** A press during a visit had a label of its own and no
  picture, though it's part of that visit: it's now a note with no label. A visit that
  started with a press, before anyone was seen, shows the frame sent with its
  notification, now kept for the page (like other snapshots, `AUDIO_RETENTION_DAYS`).
- **A visit no longer hangs when the doorbell's speaker stops taking audio** (#90). A
  phrase that hasn't started playing 20 s after it was queued ends the visit, as
  `reply_failed` (or `talkback_failed` if not even the greeting played), logged and
  notified with what was heard, instead of waiting out the 3-minute visit timeout and
  holding the speaker from the next visitor. On the rig, a visit sat silent that long
  after the visitor had answered.
- **A canvasser who already said who they are isn't asked again** (#78). When a civic
  visitor's first sentence gives their name and who they're with (*"My name is …, a
  volunteer with …"*), it's taken as who they are and Gatekeeper goes straight to their
  message, as the officer flow does with the reason (#23).
- **Daily report: a camera restart isn't a red Frigate check.** `frigate_log_errors`
  counted lines, so one camera restart (a doorbell's scheduled maintenance: ffmpeg
  crashing and the watchdog retrying ~5 times in a minute, ~56 lines) went over the
  50-line limit meant for about two dropouts. Frigate's errors are now grouped into
  bursts: one over within 3 minutes is a camera dropout, and the check fails on more than
  two dropouts or more than 50 lines outside them (an outage). The *frigate log* line
  says how many dropouts.
- **A courier making several trips isn't greeted and warned each time.** On the rig, a
  grocery delivery came in four trips. Gatekeeper greeted the courier twice, and twice
  told them to state their purpose or leave the property, the second time just after it
  had sent *Package at the front door* for the bags. Once a delivery is seen (a
  package left, or a visitor who says they're delivering), people walking up within
  `DELIVERY_TRIP_SECONDS` (180) of it or of the last trip are logged as `delivery_trip`
  and not greeted. The pickup ends it, the door rules come first, and a doorbell press
  still greets. The daily report counts the trips apart.
- **Daily report: own perception compared from when it was really running.** A deploy
  later in the day restarted it, and the report compared only the arrivals after that
  restart (on the rig, *0 of 0* instead of *21 of 21*). It now starts from its first
  track or hour of stats in the log.
- **Daily report: face matches that didn't make a recognition.** *Recognized by face*
  counted `household` records only, so a face matched over the threshold once (one short
  of `FACE_MIN_MATCHES`), or someone recognized after their greeting (no record), was
  invisible: *0 recognized* read like recognition not working. `counts.recognized` now has
  `matched` (watches whose faces matched each name) and `no_record` (recognitions with no
  `household` record), both on the line.
- **Daily report: the doorbell's weekly restart isn't a log error.** reolink-aio's *lost
  event subscription* line, and the button listener's own reconnects (now a warning), made
  every Sunday report red. Whether the button is heard again is the `doorbell_button`
  check and the *Doorbell* line.
- **Daily report: own perception's detector numbers per device.** On the day the detector
  moved to the GPU, the line read *median 251 ms on cuda*: the median of every hour, most
  on the CPU, labelled with the last hour's device. It now gives each device's fps and
  median, in order (on the rig: *on cpu 3.0 fps, median 254 ms (20 h); on cuda 5.0 fps,
  median 18 ms (3 h)*), so a GPU falling back to the CPU shows too. Its *since* stays
  within the report's window.
- **The doorbell button after the doorbell restarts.** Reolink doorbells restart weekly
  (scheduled maintenance) and after firmware updates, and their push
  events stop. reolink-aio resubscribes by itself, but logs it only at debug level, so
  nothing showed whether presses were heard again. Now, once push events have come in,
  two minutes without them make Gatekeeper reconnect, and say so.
  - **Daily report:** a *Doorbell* line with the firmware (marked when it changes, i.e.
    an update), each restart and how long until the button was heard again. The
    `doorbell_button` check fails if it isn't heard when the report runs.
- **Daily report: the time to the next arrival after someone left by the door** (the data
  for `RETURN_WINDOW_SECONDS`) skips someone stepping out of the door and back in
  (`stepped_out`), which isn't an arrival and was listed as greeted. Someone recognized by
  face before their greeting is listed as not greeted.
- **The household stepping out of the front door isn't greeted any more.** Someone who
  came out and stayed at the door more than 3 s was greeted, and warned when they didn't
  answer. On the rig that happened 3 times in 8 days (46 greeted visits), once after
  midnight: someone locking up, letting the dog out, or looking around.
  - **Now** someone who appears in the door zone with nobody else on camera then, or in
    the 30 s before (`CAME_OUT_QUIET_SECONDS`), isn't greeted however long they stay.
    They're logged `left` when they walk away, or `stepped_out` (new) when they go back in.
    A doorbell press still greets.
  - **When someone else was just on camera,** it could be a visitor's track picking up
    again at the door, so it's judged as before.
  - **Replayed** on the 3 visits from the rig's real paths: none would be greeted.
  - **Also:** someone who appears at the door and goes straight back in is logged
    `stepped_out`, instead of counting in the daily report as a porch arrival not greeted.
- **Package alerts when the light changes during a visit.** The doorstep is compared before
  and after each visit, which needs the same light. When someone switched a light on (or
  the camera's night mode or a doorbell's white LED changed), the check retried for 10
  minutes and then gave up. The frame after the visit, package and all, then became the
  "empty" doorstep, so the package was never reported.
  - **Now** it compares with the last frame from before the visit in the same light. One
    is kept per kind of light (night mode or colour, by brightness), learned by itself for
    each camera and kept for two days.
  - **A light it has never seen:** the visit waits up to 12 hours for the light from before
    to come back.
  - **Found by** the owner's test box, left just as the porch light came on.
  - **Also:** Frigate's frame keeps its shape (854x480 for a 16:9 camera) instead of being
    squeezed to 640x480.
- **Rig: recordings that lose their audio are fixed without you.** After a short camera
  dropout, Frigate's recordings could stay silent until Frigate restarted. Once, that
  was 19 hours of alerts that nobody acted on. `scripts/rig/audio-check.sh` now restarts
  Frigate itself (at most every 6 h, after any visit in progress, never during a deploy),
  sends a quiet notification when the audio is back, and alerts only when the restart
  didn't help.
- **Daily report: packages "not checked" counts visits, not retries** (#35). A visit whose
  lighting changed was counted once per retry (every minute for up to 10 minutes), and
  the visits it gave up on weren't counted at all. Retries are now counted apart, as
  "retried for the lighting".
- **The daily report's `audio_tap` check fails when the tap was down.** It only caught a tap
  lost in the middle of a turn. When the tap was already down, each turn fell back to a
  fixed recording window and the check passed, even on a day with the tap down for every
  visit. The report now counts those turns (`replies.tap_down_turns`) and fails on them.
- **No traceback when Docker's health probe gives up early.** While the models load at
  startup, a probe can time out before `/healthz` answers. Writing the answer then raised
  `BrokenPipeError`, which the daily report counted as an error in Gatekeeper's log (the
  first deploy of quick replies). Other health endpoint errors are now logged normally.
- **The daily report flags visits where the doorbell speaker didn't connect.** A new
  `talkback` check fails on `talkback_failed` and `talkback_unavailable` visits: nobody at
  the door heard anything, yet every check passed. Unclassified visits that weren't button
  presses are counted as `unclassified` rather than `pressed`.
- **The audio tap recovers after a stall.** Once the camera's audio stopped for more than
  10 s, the watchdog judged every new ffmpeg reader by the audio from before the stall and
  killed it within a second, before it could connect. The tap stayed down, and visits
  recorded fixed windows, until Gatekeeper restarted. A new reader now gets 10 s from its
  start (#41).
- **Daily report: Frigate's "Non-monotonic DTS" lines are known noise** (#43). When the
  camera stream comes back after a dropout, ffmpeg corrects its timestamps in a burst of
  these lines (97 of a sub-minute dropout's 153 errors on the rig). They're now counted as
  ignored; the dropout still shows in the watchdog's lines.
- **Daily report: each porch arrival not greeted says why** (#45). A person in a trigger
  zone whose Frigate event ended (or expired) before a visit started was dropped without a
  log line, so the report could only list the time. Gatekeeper now logs `person event <id>
  ended before a visit: …` (under the dwell, still in the door's leaving watch, or not
  started), and the report lists each arrival not greeted with how long Frigate saw the
  person and what Gatekeeper logged about it (`arrivals.why`).
- **Daily report: an arrival while Gatekeeper wasn't listening says so** (#49). After a
  deploy, someone who walked up while Gatekeeper was still starting (before it connected to
  MQTT) was listed as "nothing logged", the same as an event Gatekeeper dropped silently.
  The report now says `not listening yet (Gatekeeper starting)`, `not listening (MQTT
  disconnected)` or `before Gatekeeper's log starts (container recreated)` instead.
- **Daily report: a silent recording hour the audio check fixed isn't a failure** (#170).
  After a camera dropout, `recording_audio` failed for the hour before `audio-check.sh`
  restarted Frigate, even when the audio came back as designed. It now passes when every
  restart brought the audio back and at most 2 hours were silent; the *Recording audio*
  line still lists them. A silent hour with no restart, or an alert, still fails it.
- **Daily report: each knock heard gives its score** (#169). The *Knocks heard* line listed
  only the knocks' times; it now gives each one's classifier score and says which had
  nobody on camera or came during a visit (*0.61 (nobody on camera)*), and the JSON has
  them as `knocks.list`. The data for tuning `KNOCK_THRESHOLD`.

## [0.3.0] - 2026-10-14

Phase 1's first release: the conversation engine, conversations for officers, emergencies
and political visitors, no greeting for the household on its way out, and NVIDIA GPU
support. Each ran on the rig's porch before the release, with real visitors and the
owner's test visits.

### Added
- **The household coming out of the front door isn't greeted** (`DOOR_ZONE`, Phase 1).
  Someone who appears in Frigate's door zone and walks out of it within
  `LEAVING_WATCH_SECONDS` (3) is logged as `left`: no greeting, no notification. On the
  rig, 71 of 202 porch detections in 9 days were people coming out, and 56 of them were
  greeted. Visitors appear on the walkway, someone who stays at the door is greeted, and a
  doorbell press always greets. Person events in the next `LEAVING_COOLDOWN_SECONDS` (15)
  count as the same person. The compose stack adds a `door` zone, and the daily report
  counts the people who left this way.
  - **Nor are they greeted when they come back in soon after** (`RETURN_WINDOW_SECONDS`,
    120): someone walking up within 2 minutes of someone leaving is logged as
    `returned`. On the rig's first night with the door zone, 4 of the 6 people who left
    were back at the door 27–80 s later, and each was greeted with no answer.
- **Conversations for officers, emergencies and political visitors** (Phase 1). These are
  new classifications, checked before the others; each gets a short conversation instead of
  one reply. Every line is a `PHRASE_*` setting.
  - **Emergency** (welfare check, 911, fire, medical…): an urgent notification at once, and
    "I have alerted the resident. Please wait." Never sent away.
  - **Law enforcement:**
    - an urgent notification at once;
    - asks the reason and whether they have a warrant, then their agency, name and badge.
      If their first sentence already said why they came or whether they have a warrant,
      that isn't asked again; only the question's disclosure ("This is an automated
      assistant, and this conversation is recorded.") is said, as `PHRASE_POLICE_DISCLOSURE`;
    - with a warrant, asks them to hold it close to the camera and keep it still, and
      whether a judge signed it. Six full-resolution photos are taken from go2rtc half a
      second apart; the sharpest (over the middle of the frame) goes with the notification,
      and all are kept. If they answer before the photos are all taken, it asks them to
      keep holding it and says when it's finished (`PHRASE_POLICE_HOLD_WARRANT`,
      `PHRASE_POLICE_WARRANT_DONE`);
    - a judge-signed warrant gets "notifying the resident"; otherwise, the resident doesn't
      consent, please leave, with a firmer second request if Frigate still sees them after
      `LEAVE_CHECK_SECONDS`.
  - **Civic** (candidates, campaigns, canvassers): asks who they are and what message to pass
    on, thanks them, and notifies you with both. Campaign, petition and voting words used to
    count as a solicitor ("No solicitation. Please leave the property.").
  - The visit log gains `flow`, `details` (what was learned) and `dialogue` (every question
    and answer).
  - `WHISPER_HOTWORDS` (names Whisper should expect).
  - Pre-synthesized phrases are reused across restarts unless their text or voice changes.
  - `VISIT_TIMEOUT_SECONDS` now defaults to 180, for the longer conversations.
  - The daily report counts these conversations by kind.
- **The conversation engine** (Phase 1): replies come sooner after the visitor stops talking.
  - **Audio tap:** Gatekeeper reads the camera's audio all the time (one ffmpeg, a 30 s ring
    buffer), so listening needs no stream to be opened.
  - **Listening until the visitor is done:** it stops when they've been silent for 0.8 s, not
    after a fixed 4 s. If they start talking again while their answer is being transcribed,
    it listens on and transcribes all of it. Speech is detected with Silero VAD, the model
    faster-whisper already ships.
  - **One talkback connection per visit**, instead of one per phrase.
  - **New settings:** `AUDIO_TAP`, `VAD_THRESHOLD`, `END_SILENCE_MS`, `MAX_ANSWER_SECONDS`,
    `TALKBACK_SESSION`. Without a working tap, visits record a fixed window as before.
  - **The visit log** records how listening ended (`endpoint`) and the time from the end of
    the answer to the reply (`reply_latency`; in a conversation, to its first phrase). The
    daily report shows both, and checks the replies' speed (p90 under 3.5 s on a GPU, 7 s on
    a CPU) and that the audio tap held.
  - `scripts/replay/endpointing.py` replays recorded visits through the endpointing, for
    tuning.
- **NVIDIA GPU support (opt-in, `docker-compose.gpu.yml`):**
  - **Frigate** detects with YOLOv9 on the GPU (the `-tensorrt` image, `config.gpu.yml`), at
    about 20 ms per inference on the rig's GTX 1660 Ti against 83 ms for its default CPU
    model. A test keeps `config.gpu.yml` the same as `config.yml` apart from the GPU parts.
    `scripts/gpu/export-yolov9.sh` exports the model. Video decoding stays on the CPU: GPU
    decoding needs NVDEC, which headless server drivers leave out (README).
  - **Gatekeeper's image** can be built with the CUDA libraries Whisper needs
    (`VARIANT=cuda`, `requirements-cuda.lock`), and the override runs a larger Whisper model
    on the GPU.
  - **`WHISPER_DEVICE`** (`auto`: the GPU when there is one). **`WHISPER_COMPUTE_TYPE`** now
    defaults to `auto` (`int8` on the CPU, `int8_float16` on a GPU). If the GPU fails,
    Whisper falls back to the CPU.
  - **Measured on the rig's GTX 1660 Ti with real visits:** `large-v3-turbo` (the override's
    model) transcribes an answer in 1.1 s, against 4.0 s for `base.en` on the CPU, and hears
    names and full sentences better. `int8_float16` is 2–4× faster than `float16` on that
    card.
- **Rig tooling (`scripts/rig/`, README "Running a rig"),** for a live install that takes
  every merge:
  - **The daily report is part of the package** (`python -m gatekeeper.report`), so it
    always matches the deployed code, and it's tested. Besides the visits, notifications,
    hangs and recording audio, it now checks Frigate's frames and detector speed, Whisper's
    device and speed, Gatekeeper's and Frigate's log errors (grouped by kind, known noise
    left out), and the day's deploys. It writes JSON and Markdown as well as the ntfy
    summary.
  - **`publish-report.sh`** pushes each report to a private repository with a deploy key,
    for review.
  - **`deploy.sh`** (cron, every minute) deploys each new commit on `main`, then checks that
    Gatekeeper is healthy and Frigate gets frames, and rolls back and alerts if not.
- **Whisper logs how long each transcription took**, split into reading the audio and its
  features, and the model, with the host's CPU load; the daily report shows the medians
  (#16: a live visit takes ~1.8 s against 1.07 s for the same clip on its own).
- **The daily report says when a container's log starts mid-day.** A deploy that recreates
  a container loses its earlier log, so the report names the logs that only start then
  (#14).

### Changed
- **A turn where nobody spoke isn't transcribed**, so "Please state your purpose" comes
  ~1.5 s sooner. Whisper's text for silence always failed the speech check anyway. An
  answer said over the prompt, before listening starts, is still transcribed. The daily
  report counts the turns skipped.
- **Whisper no longer re-decodes at higher temperatures** when its output looks like
  garbage. On noise that took up to 7 s and only produced different made-up text.
- **`scripts/soak/` is now `scripts/rig/`.** Its alerts go straight to ntfy, so they also
  work while Gatekeeper is down. Update the cron lines (README, "Running a rig").

### Fixed
- **An answer that repeats the question isn't cut as its echo any more.** "Do you have a
  warrant?" "I do not have a warrant." was dropped as the prompt's own echo (an
  officer test, with a lawnmower next door). With the audio tap, words after the
  echo's end are always the visitor's.
- **Answers Whisper made up from noise are ignored** ("Thanks for watching!", "Please click
  the link in the description below"). An answer only counts if Silero VAD hears at least
  0.25 s of speech where Whisper put its words; otherwise the visit is treated as no answer.
  The daily report counts the answers ignored.

## [0.2.1] - 2026-10-13

### Fixed
Found by installing the Home Assistant add-on on a slow virtual machine:
- **Greetings and replies are no longer cut off on a slow or busy CPU.** The talkback
  session closed a fixed time after the clip started. When the CPU couldn't send the audio in
  real time, it closed mid-sentence. It now stays open until the clip's last frame has been
  sent (up to 15 s late), then holds as before. A late clip logs a warning that the CPU is
  too slow or too busy.
- **A recording that runs over its time limit is kept, not thrown away.** ffmpeg is now asked
  to stop, which makes it finish the WAV file, instead of being killed. What it recorded is
  transcribed as usual.
- **No more downloading at every start.** Kokoro's English pronunciation needs spaCy's
  `en_core_web_sm` model, which was downloaded (12.8 MB) each time the container started. It
  is now part of the image, pinned in `requirements.lock`.

## [0.2.0] - 2026-10-12

Phase 0 is done. This is 0.2.0-rc.1 unchanged, after a week on a live porch
(2026-10-05 to 2026-10-12). Every exit criterion was met:
- all 194 porch arrivals were greeted and all 136 visits were notified (7 daily reports),
  the slowest in 0.42 s;
- 0 hangs, timeouts, watchdog exits or restarts in 8 days, and Frigate's recordings kept
  their audio throughout;
- false triggers: at most 1 a day (a bush mistaken for a person at dawn, on 3 of 7 days);
- the Home Assistant add-on works on a clean Home Assistant OS (2026-10-04);
- 83% test coverage.

Seen during the soak and fixed for the next release: Whisper sometimes turns noise into
words ("Thanks for watching!"), and campaign, petition and voting words counted as a
solicitor.

### Added
- **Contributing guide and CLA:** `CONTRIBUTING.md`, and a Contributor License Agreement
  (`CLA.md`, with Lobo Dorado LLC) that covers every repository in the Gatekeeper-HA
  organization. A GitHub workflow asks first-time contributors to agree on their pull
  request and records the agreement on the `cla-signatures` branch.

## [0.2.0-rc.1] - 2026-10-04

Phase 0, "make v0.1 real": Gatekeeper now actually hears visitors, tells you about every
visit, survives camera and network failures, and runs from one tested package shared with
the Home Assistant add-on. This release candidate is being soaked on a live porch for a
week before 0.2.0.

### Breaking
- **`.env`** needs three MQTT passwords and the ntfy credentials (see the README's Quick
  start). The broker no longer accepts anonymous clients.
- **`events.jsonl` records** have new classification names (`likely_delivery`,
  `solicitor`, `service_visit`, `cooperative_other`, `no_response`, replacing
  `unknown_cooperative`/`unknown_uncooperative`) and new fields: `outcome`, `trigger` and
  `turns`. `classification` and `response` are `null` when the visitor was never greeted.
- **Ports:** Frigate's port 5000 and go2rtc's ports are no longer published on the LAN (see
  Security).
- **Run command:** the app runs as `python -m gatekeeper`; `app/main.py` is gone.

### Added
- **Notifications** via ntfy, sent right after the visitor's answer is classified, with what
  they said, the reply and Frigate's snapshot. Visits Gatekeeper couldn't talk to are
  notified too, and so are doorbell presses during a visit. The compose stack runs a
  private ntfy server; `scripts/ntfy-auth.sh` generates its credentials.
- **Doorbell button** (Reolink, via reolink-aio push events over HTTPS):
  - A press greets at once, even before Frigate has seen anyone.
  - A press during a visit or its cooldown notifies and says `REPLY_PRESSED`.
- **Home Assistant over MQTT:**
  - Gatekeeper publishes its status (with a last will), conversation state and each visit.
  - MQTT discovery creates a *Gatekeeper* device with *Last visitor* and *Conversation*
    entities.
- **Zones:** `TRIGGER_ZONES` only greets people who enter the given Frigate zones; the
  compose stack ships a `porch` zone and a street mask.
- **A second chance:** if the visitor says nothing, the no-answer reply asks again and
  Gatekeeper listens once more.
- **Health:** `GET /healthz` (port 8099), a Docker `HEALTHCHECK`, and a watchdog that exits
  on an internal hang lasting `HANG_EXIT_SECONDS` so Docker restarts Gatekeeper.
- **Retention:** visitor recordings are deleted after `AUDIO_RETENTION_DAYS` (7). Visit logs
  rotate daily and are deleted after `EVENT_LOG_RETENTION_DAYS` (30).
- **Settings:**
  - Every reply text (`REPLY_*`).
  - `SESSION_TTL_SECONDS`, `SWEEP_INTERVAL_SECONDS`, `COOLDOWN_SECONDS` and
    `VISIT_TIMEOUT_SECONDS`.
  - MQTT and ntfy credentials, `FRIGATE_API`, `REOLINK_*` and `HA_DISCOVERY_PREFIX`.
  - `LOG_LEVEL`, and `LOG_FORMAT=json`, with the visit's Frigate event id on every line.
- **Optional Home Assistant container** (compose profile `ha`) for testing.
- **Development:** unit tests (166) and CI (ruff, pytest, compose validation).
- **Soak tooling:** `scripts/soak/` holds a daily report and an hourly recording-audio
  check, sent via ntfy.

### Changed
- **One package:** the app is the `gatekeeper` Python package (`src/gatekeeper/`), installed
  by both the compose image and the Home Assistant add-on.
- **Pinned versions:** dependencies are pinned in `requirements.lock`. Images are pinned to
  Frigate 0.16.4, Mosquitto 2.0.22, go2rtc 1.9.14 and Python 3.11.16.
- **Compose:** `docker-compose.yml` builds from the repo, reads configs from it, and keeps
  state under `DATA_DIR`. `git clone && cp .env.example .env && docker compose up` works.
- **Whisper:** the compose stack uses `base.en` (more accurate than `tiny`, about 1.6 s
  slower per visit). Whisper loads at startup.
- **One visit at a time:** only one visit runs per camera. Person detections during it, or
  within `COOLDOWN_SECONDS` (90) after it, count as the same visitor.
- **English only:** the Spanish keywords were removed until multilingual support exists.

### Fixed
- **The visitor's answer was usually missed.** 96% of v0.1's logged visits had an empty
  transcript, because recording started ~3 s after the greeting ended.
  - Recording now starts with the greeting.
  - The greeting's echo is cut out by matching its words, including when its start or end
    is cut off or misheard.
- **The end of the greeting was cut off after a button press**, because the doorbell's chime
  delays playback. Talkback now stays open 5 s after each clip.
- **A stalled camera stream hung the doorbell until restart.** ffmpeg now gets an RTSP socket
  timeout (`-rw_timeout` doesn't work for RTSP) and a process timeout, and every visit is
  bounded.
- **Visits were lost without a trace.** A busy talkback, failed greeting, failed reply,
  timeout or error is now logged and notified.
- **Classification:** it matches whole words, so "ups" no longer matches "groups", and
  solicitors are checked before deliveries.
- **British voices** use Kokoro's British English pipeline.
- **Licence:** the README now says AGPL-3.0.

### Security
- **Logins:** MQTT requires them, one account per service, limited by an ACL.
- **Published ports:** only services with a login are published (Frigate 8971, MQTT 1883,
  ntfy 8090, optional Home Assistant 8123). Frigate's port 5000 and go2rtc's API, RTSP and
  WebRTC ports had no authentication; anyone on the LAN could watch the doorbell or talk
  through its speaker.
- **No STUN:** go2rtc no longer asks public STUN servers for the home's IP.
- **Secrets:** go2rtc only gets the camera variables, not the whole `.env`.

### Removed
- **Unused bits:** the `/gatekeeper_audio` and `/models` mounts, and the `alsa-utils`
  package.

## [0.1.0] - 2026-05-13

### Added
- Initial release
- Frigate MQTT event listener for person detection
- Kokoro TTS for natural-sounding voice responses
- faster-whisper (tiny model, int8) for local speech-to-text transcription
- WebRTC talkback to camera speaker via go2rtc
- Pre-synthesis of all fixed responses at startup for instant playback
- Keyword-based visitor classification (delivery, sales, maintenance, generic)
- Configurable greeting via `GREETING` environment variable
- Session management with dwell timer to prevent duplicate interactions
- Talkback lock to prevent concurrent go2rtc session conflicts
- Interaction log written to `events.jsonl`
- Support for multiple Kokoro voices (af_heart, af_bella, af_sarah, am_michael, am_adam, bm_george, bf_emma)
- Environment variable substitution for credentials in go2rtc.yaml
- `.env` file support for server IP and camera credentials
