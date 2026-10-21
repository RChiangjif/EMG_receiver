import assert from 'node:assert/strict';
import test from 'node:test';
import * as reviewUi from '../../src/emg_receiver/web/static/review_controller.js';

import {
  ReviewController,
  createReviewWaveformStore,
} from '../../src/emg_receiver/web/static/review_controller.js';


function fakeVideo() {
  const listeners = new Map();
  return {
    paused: true,
    currentTime: 0,
    duration: 10,
    playbackRate: 1,
    HAVE_FUTURE_DATA: 3,
    muted: false,
    src: '',
    playCalls: 0,
    pauseCalls: 0,
    addEventListener(type, callback) {
      if (!listeners.has(type)) listeners.set(type, []);
      listeners.get(type).push(callback);
    },
    emit(type) { (listeners.get(type) || []).forEach((callback) => callback()); },
    removeAttribute(name) { this[name] = ''; },
    load() { this.emit('emptied'); },
    async play() { this.paused = false; this.playCalls += 1; },
    pause() { this.paused = true; this.pauseCalls += 1; },
  };
}

function fakeAnimationClock() {
  let nextId = 1;
  const callbacks = new Map();
  return {
    callbacks,
    request(callback) {
      const id = nextId;
      nextId += 1;
      callbacks.set(id, callback);
      return id;
    },
    cancel(id) { callbacks.delete(id); },
    step(timestamp) {
      const pending = [...callbacks.values()];
      callbacks.clear();
      pending.forEach((callback) => callback(timestamp));
    },
  };
}

const session = {
  session_key: 'latest(walking)',
  started_epoch_ns: 1_000_000_000,
  stopped_epoch_ns: 11_000_000_000,
  camera_frames: [
    { frame_id: 1, timestamp_ns: 1_000_000_000 },
    { frame_id: 2, timestamp_ns: 6_000_000_000 },
    { frame_id: 3, timestamp_ns: 11_000_000_000 },
  ],
  exg: [], body_timeline: [], rise_timestamps_ns: [], plugin_timelines: { baseline: [] },
};

test('Review baseline uses recorded EXG replay, caches per session, and never enables the live plugin', async () => {
  const calls = [];
  const rows = [{ timestamp_ns: 1_096_000_000, state: 'STANDING', ch2_rms_mv: 0.4, ch3_rms_mv: 0.5 }];
  const controller = new ReviewController({
    video: fakeVideo(),
    api: async (path, options = {}) => {
      calls.push([path, options.method || 'GET']);
      if (path === '/review/models') return [];
      if (path.endsWith('/baseline')) return rows;
      return { ...session, session_key: path.split('/').at(-1), plugin_timelines: {} };
    },
  });
  controller.mode = 'review';
  await controller.selectSession('first');
  assert.deepEqual(controller.baselineSamples(), rows);
  await controller.setBaselineEnabled(false);
  assert.equal(controller.baselineEnabled, false);
  await controller.setBaselineEnabled(true);
  await controller.selectSession('second');
  await controller.selectSession('first');
  assert.deepEqual(calls.filter(([path]) => path.endsWith('/baseline')), [
    ['/review/sessions/first/baseline', 'GET'],
    ['/review/sessions/second/baseline', 'GET'],
  ]);
  assert.ok(calls.every(([path, method]) => method === 'GET' && !path.startsWith('/plugins')));
  controller.stopPlaybackSync();
});

test('Review baseline displays existing recorded results without running inference', async () => {
  const rows = [{ timestamp_ns: 1_000_000_000, state: 'SITTING', ch2_rms_mv: 0.3, ch3_rms_mv: 0.4 }];
  const controller = new ReviewController({
    video: fakeVideo(),
    api: async (path) => {
      assert.equal(path, '/review/sessions/recorded');
      return { ...session, session_key: 'recorded', plugin_timelines: { baseline: rows } };
    },
  });
  controller.mode = 'review';
  await controller.selectSession('recorded');
  assert.deepEqual(controller.baselineSamples(), rows);
  controller.stopPlaybackSync();
});

test('renaming a session invalidates old paths and restores Review under the new directory name', async () => {
  const video = fakeVideo();
  const requests = [];
  const renamed = { session_key: '起立測試 (第一次)', display_name: '起立測試 (第一次)' };
  const controller = new ReviewController({
    video,
    api: async (path) => {
      requests.push(path);
      if (path === '/review/models') return [];
      if (path === '/review/sessions') return [{ ...session, ...renamed }];
      assert.equal(path, `/review/sessions/${encodeURIComponent(renamed.session_key)}`);
      return { ...session, ...renamed };
    },
  });
  controller.sessions = [{ ...session }];
  controller.session = { ...session };
  controller.sessionKey = session.session_key;
  controller.playheadNs = 6_000_000_000;
  controller.baselineCache.set(session.session_key, []);
  controller.replayCache.set(`${session.session_key}\0model`, {});

  controller.renameSession(session.session_key, renamed);

  assert.equal(controller.sessionKey, renamed.session_key);
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.equal(controller.session, null);
  assert.equal(video.src, '');
  assert.equal(controller.sessions[0].session_key, renamed.session_key);
  assert.equal(controller.baselineCache.has(session.session_key), false);
  assert.equal(controller.replayCache.size, 0);
  await controller.activate('review');
  assert.equal(controller.session.session_key, renamed.session_key);
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.equal(video.playCalls, 0);
  assert.ok(video.src.includes(encodeURIComponent(renamed.session_key)));
  assert.equal(requests.filter((path) => path.includes(session.session_key)).length, 0);
  controller.stopPlaybackSync();
});

test('switching sessions during autoplay does not replay baseline for the stale selection', async () => {
  let finishPlay;
  let finishSecond;
  const playing = new Promise((resolve) => { finishPlay = resolve; });
  const secondSession = new Promise((resolve) => { finishSecond = resolve; });
  const video = fakeVideo();
  video.play = () => playing;
  const controller = new ReviewController({
    video,
    api: async (path) => {
      if (path === '/review/sessions/first') return { ...session, session_key: 'first' };
      assert.equal(path, '/review/sessions/second');
      return secondSession;
    },
  });
  controller.mode = 'review';
  const first = controller.selectSession('first', true);
  await Promise.resolve();
  const second = controller.selectSession('second');
  finishPlay();
  assert.equal(await first, null);
  finishSecond({ ...session, session_key: 'second' });
  await second;
  assert.equal(controller.session.session_key, 'second');
  controller.stopPlaybackSync();
});

test('first review activation loads newest session muted and tab switches never mutate live APIs', async () => {
  const calls = [];
  const video = fakeVideo();
  const api = async (path, options = {}) => {
    calls.push([path, options.method || 'GET']);
    if (path === '/review/sessions') return [{ session_key: 'latest(walking)' }, { session_key: 'old' }];
    if (path === '/review/models') return [];
    return session;
  };
  const modes = [];
  const controller = new ReviewController({ api, video, onModeChange: (mode) => modes.push(mode) });

  await controller.activate('review');
  const position = video.currentTime;
  await controller.activate('live');
  await controller.activate('review');

  assert.equal(controller.sessionKey, 'latest(walking)');
  assert.equal(video.muted, true);
  assert.ok(video.src.endsWith('/video?format=h264-v1'));
  assert.equal(video.playCalls, 1);
  assert.ok(video.pauseCalls >= 1);
  assert.equal(video.currentTime, position);
  assert.deepEqual(modes, ['review', 'live', 'review']);
  assert.ok(calls.every(([, method]) => method === 'GET'));
  assert.ok(calls.every(([path]) => !path.startsWith('/ble') && !path.startsWith('/sessions/')));
});

test('five-second seek uses recording timestamps and preserves paused state', async () => {
  const video = fakeVideo();
  const controller = new ReviewController({ api: async () => [], video });
  controller.session = session;
  controller.playheadNs = 6_000_000_000;
  video.paused = true;

  await controller.skip(5);

  assert.equal(controller.playheadNs, 11_000_000_000);
  assert.equal(video.currentTime, 10);
  assert.equal(video.paused, true);
  assert.equal(video.playCalls, 0);
});

test('restores the selected recording and paused playhead with its own display filter', async () => {
  const video = fakeVideo();
  video.readyState = 1;
  const calls = [];
  const controller = new ReviewController({
    video,
    getDisplayFilter: () => ({ low_hz: 10, high_hz: 90 }),
    initialSelection: { session_key: 'older(walking)', playhead_ns: 6_000_000_000 },
    api: async (path) => {
      calls.push(path);
      if (path === '/review/models') return [];
      if (path === '/review/sessions') return [{ session_key: 'newest' }, { session_key: 'older(walking)' }];
      return { ...session, session_key: 'older(walking)' };
    },
  });
  await controller.activate('review');
  assert.equal(controller.sessionKey, 'older(walking)');
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.equal(video.currentTime, 5);
  assert.equal(video.paused, true);
  assert.equal(video.playCalls, 0);
  assert.ok(calls.includes('/review/sessions/older(walking)?low_hz=10&high_hz=90'));
  await controller.activate('preprocessing');
  await controller.activate('review');
  assert.equal(video.currentTime, 5);
  assert.equal(controller.playheadNs, 6_000_000_000);
});

test('a rise opens its own session paused at the camera-aligned timestamp', async () => {
  const video = fakeVideo();
  video.readyState = 1;
  const calls = [];
  const selected = {
    ...session, session_key: 'older(walking)',
    camera_frames: [
      { timestamp_ns: 1_000_000_000 },
      { timestamp_ns: 3_000_000_000 },
      { timestamp_ns: 11_000_000_000 },
    ],
  };
  const controller = new ReviewController({
    api: async (path) => {
      calls.push(path);
      if (path === '/review/models') return [];
      if (path === '/review/sessions') return [{ session_key: 'newest' }, { session_key: selected.session_key }];
      return selected;
    },
    video,
  });
  await controller.activate('preprocessing');

  await controller.activate('review', { sessionKey: selected.session_key, timestampNs: '3000000000' });

  assert.equal(controller.mode, 'review');
  assert.equal(controller.sessionKey, 'older(walking)');
  assert.equal(controller.playheadNs, 3_000_000_000);
  assert.equal(video.currentTime, 5);
  assert.equal(video.paused, true);
  assert.equal(video.playCalls, 0);
  assert.deepEqual(calls, ['/review/models', '/review/sessions', '/review/sessions/older(walking)']);
});

test('a rise keeps its timestamp until video metadata is available', async () => {
  const video = fakeVideo();
  video.readyState = 0;
  video.duration = Number.NaN;
  const controller = new ReviewController({
    api: async (path) => {
      if (path === '/review/models') return [];
      if (path === '/review/sessions') return [{ session_key: session.session_key }];
      return session;
    },
    video,
  });
  await controller.activate('review', { sessionKey: session.session_key, timestampNs: 6_000_000_000 });
  controller.syncFromVideo();
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.equal(video.currentTime, 0);

  video.readyState = 1;
  video.duration = 8;
  controller.videoMetadataReady();
  controller.syncFromVideo();

  assert.equal(controller.pendingSeekNs, null);
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.equal(video.currentTime, 4);
  assert.equal(video.playbackRate, 0.8);
  assert.equal(video.paused, true);
});

test('a rise is positioned before an enabled model replay finishes', async () => {
  const video = fakeVideo();
  video.readyState = 1;
  let finishReplay;
  let replayRequested;
  const requested = new Promise((resolve) => { replayRequested = resolve; });
  const replay = new Promise((resolve) => { finishReplay = resolve; });
  const controller = new ReviewController({
    api: async (path) => {
      if (path === '/review/models') return [{ model_id: 'model-a', enabled: true }];
      if (path === '/review/sessions') return [{ session_key: session.session_key }];
      if (path.includes('/models/')) { replayRequested(); return replay; }
      return session;
    },
    video,
  });
  const opening = controller.activate('review', { sessionKey: session.session_key, timestampNs: 6_000_000_000 });
  await requested;

  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.equal(video.currentTime, 5);
  assert.equal(video.paused, true);
  finishReplay({ timestamps_ns: [] });
  await opening;
});

test('entering preprocessing pauses Review without mutating live acquisition or losing selection', async () => {
  const calls = [];
  const video = fakeVideo();
  const controller = new ReviewController({ api: async (path) => { calls.push(path); return []; }, video });
  controller.mode = 'review';
  controller.session = session;
  controller.sessionKey = session.session_key;
  controller.playheadNs = 6_000_000_000;
  await video.play();

  await controller.activate('preprocessing');

  assert.equal(controller.mode, 'preprocessing');
  assert.equal(video.paused, true);
  assert.equal(controller.session, session);
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.deepEqual(calls, []);
});

test('display filter refresh replaces waveform data while preserving playback and model replay', async () => {
  const video = fakeVideo();
  const calls = [];
  const draws = [];
  const original = {
    ...session,
    exg: [{ timestamp_ns: 1_000_000_000, CH1: 1, display_CH1: 0.1 }],
  };
  const filtered = {
    ...original,
    display_filter: { low_hz: 20, high_hz: 100 },
    exg: [{ timestamp_ns: 1_000_000_000, CH1: 1, display_CH1: 0.5 }],
  };
  const controller = new ReviewController({
    api: async (path) => { calls.push(path); return filtered; },
    video,
    onSession: (selected) => draws.push(selected.display_filter),
    onPlayhead: (timestamp) => draws.push(timestamp),
  });
  controller.mode = 'review';
  controller.session = original;
  controller.sessionKey = session.session_key;
  controller.playheadNs = 6_000_000_000;
  controller.replayCache.set(`${session.session_key}\0model-a`, { model_id: 'model-a' });
  const oldStore = createReviewWaveformStore(original);
  video.src = 'current-video';
  video.currentTime = 5;

  await controller.refreshWaveform();

  assert.equal(video.src, 'current-video');
  assert.equal(video.currentTime, 5);
  assert.equal(video.paused, true);
  assert.equal(video.playCalls, 0);
  assert.equal(video.pauseCalls, 0);
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.deepEqual(controller.replayFor('model-a'), { model_id: 'model-a' });
  assert.notEqual(createReviewWaveformStore(controller.session), oldStore);
  assert.equal(createReviewWaveformStore(controller.session).exgRings.get(0).at(0), 0.5);
  assert.deepEqual(draws, [{ low_hz: 20, high_hz: 100 }, 6_000_000_000]);
  assert.deepEqual(calls, ['/review/sessions/latest(walking)']);

  await video.play();
  await controller.refreshWaveform();
  assert.equal(video.paused, false);
  assert.equal(video.playCalls, 1);
  assert.equal(video.pauseCalls, 0);
});

test('returning from Live reloads the current display filter and keeps review position', async () => {
  const video = fakeVideo();
  let filter = { low_hz: 5, high_hz: 40 };
  const controller = new ReviewController({
    api: async (path) => {
      if (path === '/review/models') return [];
      if (path === '/review/sessions') return [{ session_key: session.session_key }];
      return { ...session, display_filter: filter };
    },
    video,
  });
  await controller.activate('review');
  video.currentTime = 5;
  controller.setPlayhead(6_000_000_000);
  await controller.activate('live');
  filter = { low_hz: 20, high_hz: 100 };

  await controller.activate('review');

  assert.deepEqual(controller.session.display_filter, filter);
  assert.equal(controller.playheadNs, 6_000_000_000);
  assert.equal(video.currentTime, 5);
  assert.equal(video.playCalls, 1);
  assert.equal(video.paused, true);
});

test('an older filter response cannot replace the latest waveform', async () => {
  const pending = [];
  const controller = new ReviewController({
    api: () => new Promise((resolve) => pending.push(resolve)), video: fakeVideo(),
  });
  controller.mode = 'review';
  controller.session = session;
  controller.sessionKey = session.session_key;
  const first = controller.refreshWaveform();
  const second = controller.refreshWaveform();
  pending[1]({ ...session, display_filter: { low_hz: 20, high_hz: 100 } });
  await second;
  pending[0]({ ...session, display_filter: { low_hz: 5, high_hz: 40 } });
  await first;

  assert.deepEqual(controller.session.display_filter, { low_hz: 20, high_hz: 100 });
});

test('multiple registry models enable independently and replay is cached', async () => {
  const calls = [];
  const api = async (path, options = {}) => {
    calls.push([path, options.method || 'GET']);
    if (path.includes('/models/') && !path.endsWith('/state')) return { model_id: path.split('/').at(-1) };
    return {};
  };
  const controller = new ReviewController({ api, video: fakeVideo() });
  controller.mode = 'review';
  controller.sessionKey = 'latest(walking)';

  await controller.setModelEnabled('run-a--logistic', true);
  await controller.setModelEnabled('run-b--cnn', true);
  await controller.setModelEnabled('run-a--logistic', false);
  await controller.setModelEnabled('run-a--logistic', true);

  assert.deepEqual([...controller.enabledModels].sort(), ['run-a--logistic', 'run-b--cnn']);
  const replayCalls = calls.filter(([path, method]) => method === 'GET' && path.includes('/models/'));
  assert.equal(replayCalls.filter(([path]) => path.endsWith('run-a--logistic')).length, 1);
  assert.equal(replayCalls.filter(([path]) => path.endsWith('run-b--cnn')).length, 1);
});

test('model enable state renders before its full-session replay completes', async () => {
  let finishReplay;
  let replayRequested;
  const requested = new Promise((resolve) => { replayRequested = resolve; });
  const replayResponse = new Promise((resolve) => { finishReplay = resolve; });
  const renders = [];
  const controller = new ReviewController({
    api: async (path) => {
      if (path.endsWith('/state')) return {};
      replayRequested();
      return replayResponse;
    },
    video: fakeVideo(),
    onModels: () => renders.push([...controller.enabledModels]),
  });
  controller.mode = 'review';
  controller.sessionKey = 'session-a';

  const enabling = controller.setModelEnabled('run-a--logistic', true);
  await requested;

  assert.deepEqual(renders, [[], ['run-a--logistic']]);
  finishReplay({ timestamps_ns: [], rising_probabilities: [] });
  await enabling;
  assert.deepEqual(renders, [[], ['run-a--logistic'], ['run-a--logistic']]);
});

test('queued video events after returning live cannot update review playhead', async () => {
  let playheads = 0;
  const controller = new ReviewController({
    api: async () => [], video: fakeVideo(), onPlayhead: () => { playheads += 1; },
  });
  controller.session = session;
  controller.video.currentTime = 1;
  await controller.activate('live');

  controller.syncFromVideo();

  assert.equal(playheads, 0);
});

test('deleting the selected Session releases its video, replay and selection before another is opened', async () => {
  const clock = fakeAnimationClock();
  const video = fakeVideo();
  const catalog = [];
  const controller = new ReviewController({
    video, onSessions: (rows) => catalog.push(rows),
    requestFrame: (callback) => clock.request(callback), cancelFrame: (id) => clock.cancel(id),
    api: async (path) => {
      if (path === '/review/models') return [];
      if (path === '/review/sessions') return [{ session_key: 'keep' }];
      return { ...session, session_key: 'keep' };
    },
  });
  controller.mode = 'review'; controller.session = session;
  controller.sessionKey = session.session_key;
  controller.sessions = [{ session_key: session.session_key }, { session_key: 'keep' }];
  controller.playheadNs = 6_000_000_000;
  controller.replayCache.set(`${session.session_key}\0model`, { model_id: 'model' });
  controller.replayCache.set('keep\0model', { model_id: 'keep-model' });
  video.src = 'old-video'; await controller.togglePlayback();
  controller.forgetSession(session.session_key);
  assert.equal(video.paused, true); assert.equal(video.src, '');
  assert.equal(clock.callbacks.size, 0);
  assert.equal(controller.session, null); assert.equal(controller.sessionKey, null);
  assert.equal(controller.playheadNs, null); assert.equal(controller.pendingSeekNs, null);
  assert.equal(controller.replayCache.has(`${session.session_key}\0model`), false);
  assert.equal(controller.replayCache.get('keep\0model').model_id, 'keep-model');
  assert.deepEqual(catalog.at(-1), [{ session_key: 'keep' }]);
  await controller.activate('review');
  assert.equal(controller.sessionKey, 'keep');
});

test('deleting a different Session preserves current playback and position', async () => {
  const controller = new ReviewController({ api: async () => [], video: fakeVideo() });
  controller.mode = 'review'; controller.session = session;
  controller.sessionKey = session.session_key; controller.playheadNs = 6_000_000_000;
  controller.video.currentTime = 5; controller.video.src = 'keep-video';
  await controller.video.play();
  controller.forgetSession('other');
  assert.equal(controller.video.paused, false);
  assert.equal(controller.video.src, 'keep-video'); assert.equal(controller.video.currentTime, 5);
  assert.equal(controller.playheadNs, 6_000_000_000); assert.equal(controller.session, session);
});

test('playing review samples video time at display cadence and stops in Live mode', async () => {
  const clock = fakeAnimationClock();
  const video = fakeVideo();
  const playheads = [];
  const controller = new ReviewController({
    api: async () => [],
    video,
    onPlayhead: (value) => playheads.push(value),
    requestFrame: (callback) => clock.request(callback),
    cancelFrame: (id) => clock.cancel(id),
  });
  controller.mode = 'review';
  controller.session = session;
  video.duration = 10;

  await controller.togglePlayback();
  assert.equal(clock.callbacks.size, 1);
  video.currentTime = 2.5;
  clock.step(0);
  video.currentTime = 5;
  clock.step(17);

  assert.deepEqual(playheads, [3_500_000_000, 6_000_000_000]);
  assert.equal(clock.callbacks.size, 1);
  await controller.activate('live');
  assert.equal(clock.callbacks.size, 0);
});

test('high refresh displays do not make Review redraw more than 60 times per second', async () => {
  const clock = fakeAnimationClock();
  const video = fakeVideo();
  const playheads = [];
  const controller = new ReviewController({
    api: async () => [], video,
    onPlayhead: (value) => playheads.push(value),
    requestFrame: (callback) => clock.request(callback),
    cancelFrame: (id) => clock.cancel(id),
  });
  controller.mode = 'review';
  controller.session = session;
  await controller.togglePlayback();
  controller.startPlaybackSync();
  for (let frame = 0; frame < 180; frame += 1) {
    video.currentTime = frame / 180;
    clock.step(frame * 1000 / 180);
    assert.equal(clock.callbacks.size, 1);
  }
  assert.equal(playheads.length, 60);
  assert.equal(playheads.at(-1), 1_983_333_333.3333333);
  await controller.togglePlayback();
  assert.equal(clock.callbacks.size, 0);
  video.currentTime = 2;
  await controller.togglePlayback();
  clock.step(1000);
  assert.equal(playheads.at(-1), 3_000_000_000);
  await controller.activate('preprocessing');
  assert.equal(clock.callbacks.size, 0);
});

test('Review advances continuously when Firefox repeats coarse video currentTime readings', async () => {
  const clock = fakeAnimationClock();
  const video = fakeVideo();
  let nowMs = 0;
  const playheads = [];
  const controller = new ReviewController({
    api: async () => [], video, monotonicNow: () => nowMs,
    onPlayhead: (value) => playheads.push(value),
    requestFrame: (callback) => clock.request(callback),
    cancelFrame: (id) => clock.cancel(id),
  });
  controller.mode = 'review';
  controller.session = session;
  video.currentTime = 1;
  video.readyState = 4;
  await controller.togglePlayback();
  video.emit('playing');
  clock.step(0);
  nowMs = 16.6;
  clock.step(nowMs);
  nowMs = 33.2;
  clock.step(nowMs);
  assert.deepEqual(playheads, [2_000_000_000, 2_016_600_000, 2_033_200_000]);
  // A delayed native reading must not reset the continuous playback clock.
  video.currentTime = 1.04;
  nowMs = 49.8;
  clock.step(nowMs);
  assert.equal(playheads.at(-1), 2_049_800_000);
  await controller.togglePlayback();
});

test('continuous Review clock respects buffering, seek, pause and playback rate changes', async () => {
  const video = fakeVideo();
  let nowMs = 0;
  const controller = new ReviewController({ api: async () => [], video, monotonicNow: () => nowMs });
  controller.mode = 'review'; controller.session = session;
  video.readyState = 4; video.currentTime = 1;
  await video.play(); video.emit('playing');
  nowMs = 100; controller.syncFromVideo();
  assert.equal(Math.round(controller.playheadNs), 2_100_000_000);

  video.currentTime = 1.1; video.emit('waiting');
  nowMs = 500; controller.syncFromVideo();
  assert.equal(Math.round(controller.playheadNs), 2_100_000_000);
  video.emit('playing');
  nowMs = 600; controller.syncFromVideo();
  assert.equal(Math.round(controller.playheadNs), 2_200_000_000);

  video.currentTime = 1.2; video.playbackRate = 0.5; video.emit('ratechange');
  nowMs = 800; controller.syncFromVideo();
  assert.equal(Math.round(controller.playheadNs), 2_300_000_000);
  video.currentTime = 4; video.seeking = true; video.emit('seeking');
  nowMs = 1000; controller.syncFromVideo();
  assert.equal(Math.round(controller.playheadNs), 5_000_000_000);
  video.seeking = false; video.emit('seeked');
  nowMs = 1200; controller.syncFromVideo();
  assert.equal(Math.round(controller.playheadNs), 5_100_000_000);
  video.currentTime = 4.1; video.pause(); video.emit('pause');
  nowMs = 1600; controller.syncFromVideo();
  assert.equal(Math.round(controller.playheadNs), 5_100_000_000);
});

test('stale session response cannot replace a newer selection', async () => {
  const pending = new Map();
  const api = (path) => new Promise((resolve) => pending.set(path, resolve));
  const video = fakeVideo();
  const controller = new ReviewController({ api, video });
  const first = controller.selectSession('a');
  const second = controller.selectSession('b');
  pending.get('/review/sessions/b')({ ...session, session_key: 'b' });
  await second;
  pending.get('/review/sessions/a')({ ...session, session_key: 'a' });
  await first;

  assert.equal(controller.sessionKey, 'b');
  assert.equal(controller.session.session_key, 'b');
  assert.ok(video.src.includes('/b/video'));
});

test('switching sessions stops the old recording and selects the new video before its data finishes loading', async () => {
  let finishNewSession;
  const video = fakeVideo();
  const loading = [];
  const controller = new ReviewController({
    api: (path) => path.endsWith('/new')
      ? new Promise((resolve) => { finishNewSession = resolve; })
      : Promise.resolve(session),
    video,
    onSessionLoading: (key) => loading.push(key),
  });
  controller.mode = 'review';
  await controller.selectSession('old');
  await video.play();

  const switching = controller.selectSession('new');
  assert.equal(video.paused, true);
  assert.equal(controller.session, null);
  assert.equal(controller.sessionKey, 'new');
  assert.ok(video.src.includes('/new/video'));
  assert.deepEqual(loading, ['old', 'new']);

  finishNewSession({ ...session, session_key: 'new' });
  await switching;
  assert.equal(controller.session.session_key, 'new');
});

test('a paused session redraws its model timeline when the selected file replay finishes', async () => {
  let finishReplay;
  const replayResponse = new Promise((resolve) => { finishReplay = resolve; });
  const draws = [];
  const controller = new ReviewController({
    api: async (path) => {
      if (path.includes('/models/')) return replayResponse;
      return { ...session, session_key: 'new' };
    },
    video: fakeVideo(),
    onPlayhead: (_playhead, selected) => {
      draws.push([selected.session_key, controller.replayFor('model-a')?.session_key]);
    },
  });
  controller.enabledModels.add('model-a');

  const switching = controller.selectSession('new');
  await new Promise((resolve) => setImmediate(resolve));
  assert.deepEqual(draws, [['new', undefined]]);
  finishReplay({ session_key: 'new' });
  await switching;
  assert.deepEqual(draws, [['new', undefined], ['new', 'new']]);
});

test('a model transition remains pending across rerenders and ignores repeated toggles', async () => {
  let finishState;
  const stateResponse = new Promise((resolve) => { finishState = resolve; });
  const calls = [];
  const pendingSnapshots = [];
  const controller = new ReviewController({
    api: (path, options) => {
      calls.push([path, options?.method]);
      return stateResponse;
    },
    video: fakeVideo(),
    onModels: () => pendingSnapshots.push(controller.pendingModels.get('model-a')?.enabled),
  });

  const first = controller.setModelEnabled('model-a', true);
  const repeated = controller.setModelEnabled('model-a', true);
  assert.deepEqual(pendingSnapshots, [true]);
  assert.equal(calls.length, 1);
  finishState({ enabled: true });
  await Promise.all([first, repeated]);
  assert.equal(controller.enabledModels.has('model-a'), true);
  assert.equal(controller.pendingModels.has('model-a'), false);
  assert.deepEqual(pendingSnapshots, [true, true, undefined]);
});

test('model catalog loads for Live without selecting or playing a session', async () => {
  const calls = [];
  const video = fakeVideo();
  const controller = new ReviewController({
    api: async (path) => {
      calls.push(path);
      return path === '/review/models' ? [{ model_id: 'run--cnn', enabled: false }] : [];
    },
    video,
  });

  await controller.loadModels();

  assert.deepEqual(controller.models.map((item) => item.model_id), ['run--cnn']);
  assert.deepEqual(calls, ['/review/models']);
  assert.equal(video.playCalls, 0);
  assert.equal(controller.session, null);
});

test('entering Review refreshes completed sessions while preserving current selection', async () => {
  let sessions = [{ session_key: 'old' }];
  const api = async (path) => {
    if (path === '/review/models') return [];
    if (path === '/review/sessions') return sessions;
    return { ...session, session_key: path.split('/').at(-1) };
  };
  const controller = new ReviewController({ api, video: fakeVideo() });
  await controller.activate('review');
  await controller.activate('live');
  sessions = [{ session_key: 'new' }, { session_key: 'old' }];
  await controller.activate('review');

  assert.deepEqual(controller.sessions.map((item) => item.session_key), ['new', 'old']);
  assert.equal(controller.sessionKey, 'old');
});

test('switching back to the same recorded session reuses its waveform data', () => {
  const recorded = {
    exg: [
      { timestamp_ns: 1_000_000_000, display_CH1: 0.1, display_CH2: 0.2, display_CH3: 0.3, display_CH4: 0.4 },
      { timestamp_ns: 1_004_000_000, display_CH1: 0.5, display_CH2: 0.6, display_CH3: 0.7, display_CH4: 0.8 },
    ],
  };
  const first = createReviewWaveformStore(recorded);
  const second = createReviewWaveformStore(recorded);

  assert.equal(second, first);
  assert.deepEqual([...second.exgRings.get(0).snapshot()], [0.1, 0.5].map(Math.fround));
});

test('Review tab responds before session loading and cannot reopen after switching Live', async () => {
  let finishSession;
  let sessionRequested;
  const requested = new Promise((resolve) => { sessionRequested = resolve; });
  const sessionResponse = new Promise((resolve) => { finishSession = resolve; });
  const modes = [];
  const video = fakeVideo();
  const controller = new ReviewController({
    api: async (path) => {
      if (path === '/review/models') return [];
      if (path === '/review/sessions') return [{ session_key: 'latest(walking)' }];
      sessionRequested();
      return sessionResponse;
    },
    video,
    onModeChange: (mode) => modes.push(mode),
  });

  const opening = controller.activate('review');
  await requested;
  assert.deepEqual(modes, ['review']);
  await controller.activate('live');
  finishSession(session);
  await opening;

  assert.deepEqual(modes, ['review', 'live']);
  assert.equal(controller.mode, 'live');
  assert.equal(video.playCalls, 0);
});

test('recorded video starts before enabled model replay finishes', async () => {
  let finishReplay;
  let replayRequested;
  const requested = new Promise((resolve) => { replayRequested = resolve; });
  const replayResponse = new Promise((resolve) => { finishReplay = resolve; });
  const video = fakeVideo();
  const controller = new ReviewController({
    api: async (path) => {
      if (path === '/review/models') return [{ model_id: 'demo--cnn', enabled: true }];
      if (path === '/review/sessions') return [{ session_key: 'latest(walking)' }];
      if (path.includes('/models/')) {
        replayRequested();
        return replayResponse;
      }
      return session;
    },
    video,
  });

  const opening = controller.activate('review');
  await requested;
  assert.equal(video.playCalls, 1);
  await controller.activate('live');
  finishReplay({ timestamps_ns: [], rising_probabilities: [] });
  await opening;
  assert.equal(video.paused, true);
  assert.equal(controller.mode, 'live');
});

test('model module identifies its held-out log loss rather than training loss', () => {
  assert.equal(reviewUi.modelModuleDetail({
    architecture: 'cnn', window_seconds: 1, threshold: 0.72,
    oof_log_loss: 0.31787, oof_event_f1: 0.2,
  }), 'CNN · 1.0 S · THRESHOLD 0.72 · OOF LOG LOSS 0.3179 · OOF EVENT F1 0.200');
});
