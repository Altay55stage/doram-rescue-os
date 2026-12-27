const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const {installCameraLab} = require('../apps/web/rescue-camera.js');

function node() {
  const listeners = new Map();
  return {
    addEventListener(event, callback) { listeners.set(event, callback); },
    removeEventListener(event) { listeners.delete(event); },
    emit(event) { return listeners.get(event)?.(); },
  };
}

function fixture(getUserMedia, frameCallbacks = true) {
  let now = 100;
  let frameCallback;
  const browser = Object.assign(node(), {
    navigator: {mediaDevices: getUserMedia && {getUserMedia}},
    document: node(),
    performance: {now: () => now},
  });
  const dialog = Object.assign(node(), {open: true});
  const details = Object.assign(node(), {open: true});
  const video = Object.assign(node(), {
    hidden: true, videoWidth: 640, videoHeight: 480, play: async () => {},
  });
  if (frameCallbacks) {
    video.requestVideoFrameCallback = callback => { frameCallback = callback; return 42; };
    video.cancelVideoFrameCallback = handle => { assert.equal(handle, 42); frameCallback = undefined; };
  }
  const elements = {details, dialog, video, start: node(), stop: node(), status: node(), metrics: {hidden: true}};
  installCameraLab(elements, browser);
  return {
    ...elements, browser,
    frame(timestamp, presentedFrames) { frameCallback(timestamp, {presentedFrames}); },
    setTime(value) { now = value; },
  };
}

function fakeStream() {
  const track = Object.assign(node(), {stops: 0, stop() { this.stops++; }});
  return {track, stream: {getTracks: () => [track], getVideoTracks: () => [track]}};
}

test('settings opt-in has an initially hidden, muted preview', () => {
  const html = fs.readFileSync('apps/web/rescue-os.html', 'utf8');
  assert.match(html, /src="\/rescue-camera.js"/);
  assert.match(html, /<details id="camera-lab">[\s\S]*<video[^>]+muted playsinline hidden/);
});

test('only explicit activation acquires video; presented frames report latency and cadence', async () => {
  const {track, stream} = fakeStream();
  let acquisitions = 0;
  const ui = fixture(async constraints => {
    assert.equal(constraints.audio, false);
    acquisitions++;
    return stream;
  });
  ui.details.emit('toggle');
  assert.equal(acquisitions, 0);
  assert.equal(ui.stop.disabled, true);
  await ui.start.emit('click');
  assert.equal(acquisitions, 1);
  assert.equal(ui.video.srcObject, stream);
  ui.frame(220, 4);
  assert.match(ui.metrics.textContent, /640 × 480.*120 ms/);
  ui.frame(1220, 29);
  assert.match(ui.metrics.textContent, /25\.0 im\/s/);
  ui.stop.emit('click');
  assert.equal(track.stops, 1);
  assert.equal(ui.video.srcObject, null);
  assert.equal(ui.metrics.hidden, true);
  assert.equal(ui.start.disabled, false);
});

test('permission denial and unavailable browser are explicit', async () => {
  const denied = fixture(async () => { throw Object.assign(new Error(), {name: 'NotAllowedError'}); });
  await denied.start.emit('click');
  assert.match(denied.status.textContent, /refusée/);
  assert.equal(denied.start.disabled, false);
  const missing = fixture(async () => { throw Object.assign(new Error(), {name: 'NotFoundError'}); });
  await missing.start.emit('click');
  assert.match(missing.status.textContent, /Aucune caméra/);
  const unsupported = fixture();
  assert.equal(unsupported.start.disabled, true);
  assert.match(unsupported.status.textContent, /localhost/);
});

test('closing settings while permission is pending discards the delayed stream', async () => {
  const {track, stream} = fakeStream();
  let grant;
  const ui = fixture(() => new Promise(resolve => { grant = resolve; }));
  const activation = ui.start.emit('click');
  ui.dialog.open = false;
  ui.dialog.emit('close');
  grant(stream);
  await activation;
  assert.equal(track.stops, 1);
  assert.equal(ui.video.hidden, true);
  assert.equal(ui.video.srcObject, null);
});

test('fallback reports first loaded image and releases on backgrounding or device removal', async () => {
  const {track, stream} = fakeStream();
  const ui = fixture(async () => stream, false);
  await ui.start.emit('click');
  ui.setTime(300);
  ui.video.emit('loadeddata');
  assert.match(ui.metrics.textContent, /200 ms/);
  assert.doesNotMatch(ui.metrics.textContent, /im\/s/);
  track.emit('ended');
  assert.match(ui.status.textContent, /interrompu/);
  assert.equal(track.stops, 1);
  await ui.start.emit('click');
  ui.browser.document.hidden = true;
  ui.browser.document.emit('visibilitychange');
  assert.equal(track.stops, 2);
  assert.equal(ui.video.hidden, true);
});
