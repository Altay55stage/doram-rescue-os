const assert = require('node:assert/strict');
const fs = require('node:fs');
const {bindPolling, liveGuidance, liveInitialZone, planningArea, snapshotClock, validPerimeter, validPlanningRadius} = require('../apps/web/rescue-operation.js');
const html = fs.readFileSync('apps/web/rescue-os.html', 'utf8');
assert.doesNotMatch(html, /spies-bar|obs-mode-group|SIMULATED|REPLAY|demo-|Laboratoire scientifique/);
assert.match(html, /id="mission-map"/);
assert.equal((html.match(/<dt>/g) || []).length, 6);
assert.match(html, /<details id="technical">[\s\S]*id="spectrum"[\s\S]*id="waterfall"/);
assert.equal(validPerimeter([[47, 6], [47, 6.001], [47.001, 6]]), true);
assert.match(html, /id="planning-radius"[^>]+value="250"/);
for (const radius of [25, 250, 5000]) assert.equal(validPlanningRadius(radius), true);
for (const radius of [24, 5001, 25.5, '250', NaN]) assert.equal(validPlanningRadius(radius), false);
const proposed = {kind: 'PLANNING_AREA', radius_m: 250,
  center: {mode: 'REAL', latitude_deg: 47, longitude_deg: 6}};
assert.deepEqual(planningArea({active: true, planning_area: proposed}), {center: [47, 6], radius: 250});
for (const payload of [{active: true}, {active: false, planning_area: proposed},
  {active: true, planning_area: {...proposed, kind: 'COVERAGE'}},
  {active: true, planning_area: {...proposed, center: {...proposed.center, mode: 'REPLAY'}}}]) {
  assert.equal(planningArea(payload), null);
}
for (const polygon of [[], [[0, 0], [1, 1], [2, 2]], [[47, 6], [47, 6.001], [Infinity, 6]], [[0, 179], [0, -179], [2, 179]]]) {
  assert.equal(validPerimeter(polygon), false);
}
const now = Date.parse('2026-12-24T00:00:00Z');
assert.equal(snapshotClock(null, 10, 90), null);
assert.deepEqual(snapshotClock(new Date(now).toUTCString(), 10, 90), {
  utcUpperMs: now + 1080, localMonotonicMs: 90,
});
const current = {current: true, points: [{captured_utc: '2026-12-23T23:59:58Z'}]};
const guide = {mode: 'REAL', live_age_limit_s: 120, sources: [current]};
assert.equal(liveGuidance({mode: 'REAL', map_guidance: guide}, now), current);
assert.equal(liveGuidance({mode: 'REPLAY', map_guidance: guide}, now), null);
assert.equal(liveGuidance({mode: 'REAL', map_guidance: {...guide, mode: 'SIMULATED'}}, now), null);
assert.equal(liveGuidance({mode: 'REAL', map_guidance: guide}, now + 121000), null);
const zone = {mode: 'REAL', status: 'CONDITIONAL_INITIAL', method: 'CALIBRATED_LOG_DISTANCE_SINGLE_POSITION',
  receiver_center: {x_m: 0, y_m: 0}, uncertainty: {radius_m: 6}, observed_utc: '2026-12-23T23:59:58Z'};
assert.equal(liveInitialZone(zone, now), zone);
assert.equal(liveInitialZone(zone, now + 44000), null);
for (const changes of [{mode: 'REPLAY'}, {mode: 'SIMULATED'}, {receiver_center: null},
  {uncertainty: {radius_m: Infinity}}, {uncertainty: {radius_m: 251}}, {status: 'UNKNOWN'}]) {
  assert.equal(liveInitialZone({...zone, ...changes}, now), null);
}
console.log('rescue-operation: real-only guidance and conditional initial circle, perimeter and map-first markup passed');

const page = new EventTarget();
page.document = new EventTarget();
const timers = new Set();
page.setInterval = fn => {timers.add(fn); return fn;};
page.clearInterval = fn => timers.delete(fn);
let polls = 0, suspensions = 0;
const emit = type => page.dispatchEvent(new Event(type));
bindPolling(page, () => ++polls, () => ++suspensions);
assert.equal(timers.size, 1);
emit('pageshow');
assert.equal(timers.size, 1);
emit('offline');
emit('online');
assert.equal(suspensions, 1);
assert.equal(polls, 3);
for (let restore = 0; restore < 2; restore++) {
  emit('pagehide');
  assert.equal(timers.size, 0);
  emit('pageshow');
  assert.equal(timers.size, 1);
}
assert.equal(polls, 5);
assert.equal(suspensions, 3);
