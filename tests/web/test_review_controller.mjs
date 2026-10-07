import assert from 'node:assert/strict';
import test from 'node:test';
import * as reviewUi from '../../src/emg_receiver/web/static/review_controller.js';

import {
  ReviewController,
  createReviewWaveformStore,
} from '../../src/emg_receiver/web/static/review_controller.js';


function fakeVideo() {
  return {
    paused: true,
    currentTime: 0,
    duration: 10,
    playbackRate: 1,
    muted: false,
    src: '',
    playCalls: 0,
    pauseCalls: 0,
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
    step() {
      const pending = [...callbacks.values()];
      callbacks.clear();
      pending.forEach((callback) => callback());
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
  exg: [], body_timeline: [], rise_timestamps_ns: [], plugin_timelines: {},
};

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

test('playing review samples video time every animation frame and stops in Live mode', async () => {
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
  clock.step();
  video.currentTime = 5;
  clock.step();

  assert.deepEqual(playheads, [3_500_000_000, 6_000_000_000]);
  assert.equal(clock.callbacks.size, 1);
  await controller.activate('live');
  assert.equal(clock.callbacks.size, 0);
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
