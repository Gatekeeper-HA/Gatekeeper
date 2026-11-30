// The Live page (live.py): the door's video and sound over WebRTC, through go2rtc, and
// talking back. The page gives its token, how often a talk is renewed (RENEW_SECONDS), and
// with Cloud Plus the relay's STUN and TURN servers, for away from home.
const RENEW = Number(document.body.dataset.renew) || 10;
const TOKEN = document.body.dataset.token;
let ICE = [];
try { ICE = JSON.parse(document.body.dataset.ice || '[]'); } catch (e) { ICE = []; }
// How long to wait for this side's addresses at most: the relay's take a moment to get.
const GATHER = ICE.length ? 4000 : 2000;
// Once the relay's address is in, how long to wait for any others before going.
const SETTLE = 250;
const NO_PATH = ICE.length ? 'even through the relay.' :
  'is go2rtc\'s port 8555 open on this network?';
const video = document.getElementById('video');
const state = document.getElementById('state');
const talkButton = document.getElementById('talk');

// This side's addresses in the offer: Gatekeeper passes it on in one go. The browser can take
// seconds more to say it has them all (a network that never answers the relay), so once the
// relay's address is in, with a moment for the rest, that's enough: it reaches the hub from
// anywhere. The home network's own addresses come first.
function gathered(conn) {
  return new Promise(done => {
    if (conn.iceGatheringState === 'complete') return done();
    conn.onicegatheringstatechange = () => conn.iceGatheringState === 'complete' && done();
    conn.onicecandidate = e => {
      if (e.candidate && / typ relay( |$)/.test(e.candidate.candidate)) setTimeout(done, SETTLE);
    };
    setTimeout(done, GATHER);
  });
}
function offer(path, conn) {
  return fetch(path, {
    method: 'POST', body: conn.localDescription.sdp,
    headers: {'Content-Type': 'application/sdp', 'X-Token': TOKEN},
  });
}
function post(path) {
  return fetch(path, {method: 'POST', headers: {'X-Token': TOKEN}});
}

// One line says how things are: while talking (or starting to), the talk's; otherwise the
// video's. Each start replaces the one before, so a slow answer to an old one is dropped.
let pc = null, hdNow = false, videoError = '', talkText = '';
function videoText() {
  if (videoError) return videoError;
  if (!pc) return '';
  const s = pc.connectionState;
  return s === 'connected' ? (hdNow ? 'Live, HD' : 'Live') :
    s === 'failed' ? 'Could not connect: ' + NO_PATH :
    s === 'disconnected' ? 'Reconnecting...' : 'Connecting...';
}
function show() { state.textContent = talkText || videoText(); }

async function start(hd) {
  if (pc) pc.close();
  const mine = pc = new RTCPeerConnection({iceServers: ICE});
  hdNow = hd;
  videoError = '';
  show();
  mine.addTransceiver('video', {direction: 'recvonly'});
  mine.addTransceiver('audio', {direction: 'recvonly'});
  const stream = new MediaStream();
  video.srcObject = stream;
  mine.ontrack = e => stream.addTrack(e.track);
  mine.onconnectionstatechange = () => pc === mine && show();
  await mine.setLocalDescription(await mine.createOffer());
  await gathered(mine);
  if (pc !== mine) return;
  const r = await offer('offer?hd=' + (hd ? 1 : 0), mine);
  const answer = await r.text();
  if (pc !== mine) return;
  if (!r.ok) { videoError = 'Could not start: ' + answer; show(); return; }
  await mine.setRemoteDescription({type: 'answer', sdp: answer});
}

// Talking back. Tapping Talk again while it starts cancels it.
let talk = null, renew = null, talking = false, sent = false, attempt = 0;
function talkSays(text) { talkText = text; show(); }

async function startTalk() {
  if (!window.isSecureContext || !navigator.mediaDevices) {
    state.textContent = 'Talking back needs this page over https:// (WEB_TLS).';
    return;
  }
  const me = ++attempt;
  talking = true;
  talkButton.textContent = 'Cancel';
  talkSays('Starting the microphone...');
  let mic;
  try {
    mic = await navigator.mediaDevices.getUserMedia(
      {audio: {echoCancellation: true, noiseSuppression: true, autoGainControl: true}});
  } catch (e) {
    if (me === attempt) { stopTalk(); state.textContent = 'No microphone: ' + e.message; }
    return;
  }
  if (me !== attempt) { for (const t of mic.getTracks()) t.stop(); return; }
  const conn = talk = new RTCPeerConnection({iceServers: ICE});
  // sendrecv, not sendonly: go2rtc takes a connection that only sends as a new source for
  // the stream, and never passes it on. With sendrecv it's a viewer whose sound goes to the
  // camera's speaker (its backchannel), as with Gatekeeper's own voice (talkback.py).
  for (const track of mic.getAudioTracks()) conn.addTransceiver(track, {direction: 'sendrecv'});
  conn.onconnectionstatechange = () => {
    if (talk !== conn) return;
    if (conn.connectionState === 'connected') {
      talkButton.textContent = 'Stop talking';
      talkSays('Talking: they hear you at the door');
    } else if (conn.connectionState === 'failed') {
      stopTalk();
      state.textContent = 'Could not connect the microphone: ' + NO_PATH;
    }
  };
  talkSays('Connecting the microphone...');
  await conn.setLocalDescription(await conn.createOffer());
  await gathered(conn);
  if (me !== attempt) return;
  sent = true;  // Gatekeeper steps out as soon as this arrives
  const r = await offer('talk', conn);
  const answer = await r.text();
  if (me !== attempt) { if (r.ok) post('talk/end'); return; }
  if (!r.ok) { stopTalk(); state.textContent = 'Could not talk: ' + answer; return; }
  await conn.setRemoteDescription({type: 'answer', sdp: answer});
  renew = setInterval(() => post('talk/alive'), RENEW * 1000);
}

function stopTalk() {
  attempt++;  // a start still under way gives up
  if (renew) clearInterval(renew);
  if (talk) {
    for (const s of talk.getSenders()) if (s.track) s.track.stop();
    talk.close();
  }
  if (sent) post('talk/end');
  talk = renew = null;
  talking = sent = false;
  talkButton.textContent = 'Talk';
  talkSays('');
}

talkButton.onclick = () => talking ? stopTalk() : startTalk();
window.addEventListener('pagehide', () => talking && stopTalk());
document.getElementById('sd').onclick = () => start(false);
document.getElementById('hd').onclick = () => start(true);
document.getElementById('sound').onclick = () => { video.muted = !video.muted;
  document.getElementById('sound').textContent = video.muted ? 'Sound on' : 'Sound off'; };
start(false);
