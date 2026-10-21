import assert from 'node:assert/strict';
import test from 'node:test';

import { EpochPreview } from '../../src/emg_receiver/web/static/epoch_preview.js';

globalThis.ResizeObserver = class { observe() {} };

function element() {
  const events = new Map();
  const attributes = new Map();
  const classes = new Set();
  return {
    attributes, classes, style: {},
    addEventListener(name, callback) { events.set(name, callback); },
    emit(name) { events.get(name)?.(); },
    setAttribute(name, value) { attributes.set(name, value); },
    classList: {
      add(name) { classes.add(name); },
      remove(name) { classes.delete(name); },
      toggle(name, enabled) { if (enabled) classes.add(name); else classes.delete(name); },
    },
  };
}

function fixture(api, options = {}) {
  const elements = new Map();
  const root = element();
  root.querySelector = (selector) => {
    if (!elements.has(selector)) elements.set(selector, element());
    return elements.get(selector);
  };
  const video = root.querySelector('#epoch-preview-video');
  Object.assign(video, {
    readyState: 1, duration: 6, currentTime: 0, paused: true, playCount: 0,
    async play() { this.playCount += 1; this.paused = false; this.emit('play'); },
    pause() { this.paused = true; this.emit('pause'); },
    removeAttribute(name) { delete this[name]; },
    load() { this.currentTime = 0; },
  });
  const poses = [];
  const overlay = { setMode() {}, setRecordedPose(pose) { poses.push(pose); } };
  const preview = new EpochPreview({ root, api, overlay, requestFrame: () => 1, cancelFrame() {}, ...options });
  preview.activate();
  return { preview, root, video, poses };
}

const second = 1_000_000_000;
const session = {
  session_key: 'demo(walking)',
  camera_frames: Array.from({ length: 13 }, (_, index) => ({ timestamp_ns: index * second })),
  body_timeline: Array.from({ length: 13 }, (_, index) => ({
    timestamp_ns: index * second, pose_landmarks: [{ x: index, y: 0, z: 0 }],
  })),
};
const epoch = {
  session_key: session.session_key, event_index: 1, timestamp_ns: String(5 * second),
  start_seconds: -1, end_seconds: 4,
};

test('clearing a deleted epoch stops playback and removes its saved selection and overlay', async () => {
  const { preview, video, poses } = fixture(async () => session);
  await preview.select(epoch);
  assert.equal(video.paused, false);
  preview.clear();
  assert.equal(video.paused, true);
  assert.equal(video.src, undefined);
  assert.equal(preview.window, null);
  assert.equal(preview.session, null);
  assert.equal(preview.playButton.disabled, true);
  assert.equal(preview.progress.disabled, true);
  assert.equal(preview.riseMarker.hidden, true);
  assert.deepEqual(poses.at(-1), []);
  preview.sync();
  preview.deactivate();
});

test('restores camera visibility and a saved fast-view position without autoplay', async () => {
  const { preview, video, root, poses } = fixture(async () => session, { cameraVisible: true });
  await preview.select(epoch, { timestampNs: 7 * second, autoplay: false });
  assert.equal(root.classes.has('camera-visible'), true);
  assert.equal(preview.cameraVisible, true);
  assert.equal(video.currentTime, 3.5);
  assert.equal(preview.progress.value, '2');
  assert.equal(video.paused, true);
  assert.equal(video.playCount, 0);
  assert.deepEqual(poses.at(-1), session.body_timeline[7].pose_landmarks);
  preview.deactivate();
});

test('fast view loads only camera metadata, aligns pose and reuses the session for another epoch', async () => {
  const requests = [];
  const { preview, video, poses } = fixture(async (url) => { requests.push(url); return session; });

  await preview.select(epoch);

  assert.deepEqual(requests, ['/review/sessions/demo(walking)/camera']);
  assert.equal(video.playbackRate, 0.5);
  assert.equal(video.currentTime, 2);
  assert.equal(video.paused, false);
  assert.equal(preview.progress.min, '-1');
  assert.equal(preview.progress.max, '4');
  assert.equal(preview.riseMarker.hidden, false);
  assert.equal(preview.riseMarker.style.left, '20%');
  assert.equal(preview.riseTime.textContent, '起立 t = 0.00 S · 影片 5.00 S');
  assert.deepEqual(poses.at(-1), session.body_timeline[4].pose_landmarks);

  video.currentTime = 2.5;
  preview.sync();
  assert.equal(preview.progress.value, '0');
  assert.deepEqual(poses.at(-1), session.body_timeline[5].pose_landmarks);
  preview.render(5 * second - 100);
  assert.equal(preview.time.textContent, 't = +0.00 S');

  await preview.select({ ...epoch, event_index: 2, timestamp_ns: String(7 * second) });
  assert.equal(requests.length, 1);
  assert.equal(video.currentTime, 3);
  preview.deactivate();
});

test('renaming the selected session reloads its new video path and preserves the paused playhead', async () => {
  const requests = [];
  const { preview, video } = fixture(async (url) => { requests.push(url); return session; });
  await preview.select({ ...epoch });
  preview.seek(5 * second);

  await preview.renameSession('demo(walking)', { session_key: '起立測試 (第一次)', display_name: '起立測試 (第一次)' });

  assert.equal(preview.window.session_key, '起立測試 (第一次)');
  assert.equal(preview.sessionKey, '起立測試 (第一次)');
  assert.ok(video.src.includes(encodeURIComponent('起立測試 (第一次)')));
  assert.equal(video.currentTime, 2.5);
  assert.equal(video.paused, true);
  assert.equal(preview.cache.has('demo(walking)'), false);
  assert.deepEqual(requests, [
    '/review/sessions/demo(walking)/camera',
    `/review/sessions/${encodeURIComponent('起立測試 (第一次)')}/camera`,
  ]);
  preview.deactivate();
});

test('the rise marker follows the playable range when the recording clips an epoch', async () => {
  const { preview } = fixture(async () => session);
  await preview.select({ ...epoch, timestamp_ns: String(second / 2) });
  assert.equal(preview.progress.min, '-0.5');
  assert.equal(preview.progress.max, '4');
  assert.ok(Math.abs(parseFloat(preview.riseMarker.style.left) - 100 / 9) < 1e-9);
  assert.equal(preview.riseMarker.hidden, false);
  assert.equal(preview.riseTime.textContent, '起立 t = 0.00 S · 影片 0.50 S');
  preview.deactivate();
});

test('camera toggle keeps the pose and playback running; playback stops at the epoch boundary', async () => {
  const { preview, video, root } = fixture(async () => session);
  await preview.select(epoch);
  const playCount = video.playCount;
  const currentTime = video.currentTime;

  preview.toggleCamera();
  assert.equal(root.classes.has('camera-visible'), true);
  assert.equal(preview.cameraButton.attributes.get('aria-pressed'), 'true');
  preview.toggleCamera();
  assert.equal(root.classes.has('camera-visible'), false);
  assert.equal(video.playCount, playCount);
  assert.equal(video.currentTime, currentTime);
  assert.equal(video.paused, false);

  video.currentTime = 5;
  preview.sync();
  assert.equal(video.paused, true);
  assert.equal(video.currentTime, 4.5);
  assert.equal(preview.progress.value, '4');
  await preview.play();
  assert.equal(video.currentTime, 2);
  preview.deactivate();
  assert.equal(video.paused, true);
  assert.equal(preview.loop.running, false);
});

test('leaving preprocessing during loading prevents background playback', async () => {
  let resolve;
  const { preview, video } = fixture(() => new Promise((done) => { resolve = done; }));
  const loading = preview.select(epoch);
  preview.deactivate();
  resolve(session);
  await loading;

  assert.equal(video.paused, true);
  assert.equal(video.playCount, 0);
  assert.equal(preview.loop.running, false);
});

test('a slower previous selection cannot replace the most recently selected epoch', async () => {
  const pending = new Map();
  const { preview } = fixture((url) => new Promise((resolve) => pending.set(url, resolve)));
  const old = preview.select(epoch);
  const nextEpoch = { ...epoch, session_key: 'next', event_index: 2 };
  const next = preview.select(nextEpoch);
  pending.get('/review/sessions/next/camera')({ ...session, session_key: 'next' });
  await next;
  pending.get('/review/sessions/demo(walking)/camera')(session);
  await old;

  assert.equal(preview.sessionKey, 'next');
  assert.equal(preview.isSelected(nextEpoch), true);
  preview.deactivate();
});
