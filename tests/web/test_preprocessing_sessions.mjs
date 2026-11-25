import assert from 'node:assert/strict';
import test from 'node:test';

import { PreprocessingPage, sessionCountText } from '../../src/emg_receiver/web/static/preprocessing_page.js';
import { EpochPreview } from '../../src/emg_receiver/web/static/epoch_preview.js';
import { ReviewController } from '../../src/emg_receiver/web/static/review_controller.js';
import { ModePreferences } from '../../src/emg_receiver/web/static/mode_preferences.js';

test('renaming a session updates checkbox, epochs, persisted selections and subsequent API paths', async () => {
  const originalPrompt = globalThis.prompt;
  const names = ['起坐 (第一次)', '起坐 (第二次)'];
  globalThis.prompt = () => names.shift();
  const requests = [];
  const session = { session_key: 'old', display_name: 'old' };
  const control = { value: 'old', checked: true };
  const row = {
    dataset: { sessionKey: 'old' },
    querySelector: (selector) => selector === 'input' ? control : { setAttribute() {} },
  };
  const button = { disabled: false, closest: () => row, setAttribute() {} };
  const name = { textContent: 'old' };
  const headings = [{ textContent: '' }, { textContent: '' }];
  const preferences = new ModePreferences({ getItem: () => null, setItem() {} });
  const review = new ReviewController({ api: async () => [], video: null });
  review.sessionKey = 'old';
  review.playheadNs = 123;
  review.sessions = [{ ...session }];
  const page = Object.assign(Object.create(PreprocessingPage.prototype), {
    api: async (path, options) => {
      requests.push(path);
      const { display_name: displayName } = JSON.parse(options.body);
      return { session_key: displayName, display_name: displayName };
    },
    preview: Object.assign(Object.create(EpochPreview.prototype), { cache: new Map(), window: null }),
    selectedSessions: new Set(['old']),
    savedPreview: { session_key: 'old', timestamp_ns: '123' },
    windows: [
      { session_key: 'old', display_name: 'old', event_index: 1 },
      { session_key: 'other', display_name: 'other', event_index: 1 },
    ],
    events: { querySelectorAll: () => headings },
    form: { getAttribute: () => 'false', setAttribute() {} },
    status: { classList: { add() {}, remove() {} } },
    initialized: true, requestVersion: 0, preferences,
    event: { value: 'rise' }, pipeline: { value: 'raw' }, low: { value: 4 }, high: { value: 40 },
    plotControls: [], featureControls: [],
    onSessionRenamed: (oldKey, renamed) => review.renameSession(oldKey, renamed),
  });
  try {
    await page.renameSession(session, name, button);
    assert.equal(session.session_key, '起坐 (第一次)');
    assert.equal(control.value, '起坐 (第一次)');
    assert.equal(row.dataset.sessionKey, '起坐 (第一次)');
    assert.deepEqual([...page.selectedSessions], ['起坐 (第一次)']);
    assert.equal(page.windows[0].session_key, '起坐 (第一次)');
    assert.equal(page.windows[1].session_key, 'other');
    assert.ok(headings[0].textContent.includes('起坐 (第一次)'));
    assert.equal(page.savedPreview.session_key, '起坐 (第一次)');
    assert.deepEqual(preferences.get('preprocessing').sessions, ['起坐 (第一次)']);
    assert.equal(preferences.get('preprocessing').preview.session_key, '起坐 (第一次)');
    assert.equal(review.sessionKey, '起坐 (第一次)');
    assert.equal(review.playheadNs, 123);
    await page.renameSession(session, name, button);
    assert.deepEqual(requests, ['/review/sessions/old', `/review/sessions/${encodeURIComponent('起坐 (第一次)')}`]);
    assert.equal(button.disabled, false);
  } finally {
    globalThis.prompt = originalPrompt;
  }
});

test('deleting a sit epoch sends the sit event and updates only the sit count', async () => {
  const originalConfirm = globalThis.confirm;
  globalThis.confirm = () => true;
  const requests = [];
  const small = { textContent: '' };
  const row = { dataset: { sessionKey: 'demo', riseCount: '21', sitCount: '21' }, querySelector: () => small };
  const kept = { session_key: 'demo', event: 'sit', event_index: 2, timestamp_ns: '200' };
  const removed = { session_key: 'demo', event: 'sit', event_index: 1, timestamp_ns: '100' };
  const count = { textContent: '' };
  const page = Object.assign(Object.create(PreprocessingPage.prototype), {
    api: async (path, options) => {
      requests.push([path, options.method]);
      return { session_key: 'demo', event: 'sit', event_index: 1, timestamp_ns: '100', remaining_count: 20 };
    },
    preview: { window: null },
    savedPreview: { session_key: 'demo', timestamp_ns: '100', event: 'rise' },
    charts: new Map(), windows: [removed, kept], visibleCanvases: new Set(), zooms: new WeakMap(),
    observer: { unobserve() {} },
    sources: { children: [row] },
    events: { querySelectorAll: () => [] },
    count, status: { classList: { add() {}, remove() {} } },
    event: { value: 'sit' }, pipeline: { value: 'erp_bandpass' }, low: { value: 4 }, high: { value: 40 },
    plotControls: [], featureControls: [], rangeMode: { value: 'fixed' }, scale: { checked: false },
    initialized: false, selectedSessions: new Set(['demo']),
  });
  try {
    await page.deleteEpoch(removed, { disabled: false });
    assert.deepEqual(requests, [['/preprocessing/sessions/demo/labels/1?timestamp_ns=100&event=sit', 'DELETE']]);
    assert.deepEqual(page.windows, [{ ...kept, event_index: 1 }]);
    assert.equal(small.textContent, '21 RISES · 20 SITS');
    assert.equal(count.textContent, '1 SIT WINDOWS');
    assert.deepEqual(page.savedPreview, { session_key: 'demo', timestamp_ns: '100', event: 'rise' });
    assert.equal(sessionCountText({ riseCount: '3' }), '3 RISES · 0 SITS');
  } finally {
    globalThis.confirm = originalConfirm;
  }
});

test('stairs sessions count step-ups and step-downs', () => {
  assert.equal(sessionCountText({ labelMode: 'bend_knee_to_stand', riseCount: '10', sitCount: '9' }), '10 UP · 9 DOWN');
  assert.equal(sessionCountText({ labelMode: 'sit_to_stand', riseCount: '2', sitCount: '1' }), '2 RISES · 1 SITS');
});

test('parallel view fetches both events and deleting one renumbers only its own column', async () => {
  const originalConfirm = globalThis.confirm;
  globalThis.confirm = () => true;
  const requests = [];
  const small = { textContent: '' };
  const row = {
    dataset: { sessionKey: 'stairs', labelMode: 'bend_knee_to_stand', riseCount: '2', sitCount: '2' },
    querySelector: () => small,
  };
  const page = Object.assign(Object.create(PreprocessingPage.prototype), {
    api: async (path, options) => {
      requests.push([path, options?.method ?? 'GET']);
      if (options?.method === 'DELETE') {
        return { session_key: 'stairs', event: 'sit', event_index: 1, timestamp_ns: '300', remaining_count: 1 };
      }
      const event = new URLSearchParams(path.split('?')[1]).get('event');
      return {
        session_key: 'stairs', display_name: 'stairs', event, label_mode: 'bend_knee_to_stand',
        event_label: event === 'sit' ? 'STANDING → BEND KNEE' : 'BEND KNEE → STANDING',
        onset_hip_degrees: event === 'sit' ? 165 : null, transition_label: event === 'sit' ? 'BEND KNEE' : null,
        start_seconds: -1, end_seconds: 4, feature_window_seconds: 0.1, feature_window_samples: 25,
        windows: [
          { event_index: 1, timestamp_ns: event === 'sit' ? '300' : '100' },
          { event_index: 2, timestamp_ns: event === 'sit' ? '400' : '200' },
        ],
      };
    },
    preview: { window: null },
    savedPreview: null,
    charts: new Map(), visibleCanvases: new Set(), zooms: new WeakMap(),
    observer: { unobserve() {} },
    sources: { querySelectorAll: () => [{ value: 'stairs' }], children: [row] },
    events: { querySelectorAll: () => [] },
    form: { setAttribute() {} },
    count: { textContent: '' }, status: { classList: { add() {}, remove() {} } },
    windowRange: {}, featureDetail: {},
    event: { value: 'both' }, pipeline: { value: 'erp_bandpass', selectedOptions: [{ textContent: 'ERP' }] },
    low: { value: 4 }, high: { value: 40 },
    plotControls: [], featureControls: [], rangeMode: { value: 'fixed' }, scale: { checked: false },
    initialized: false, requestVersion: 0, selectedSessions: new Set(['stairs']),
    renderWindows() {},
  });
  try {
    await page.apply();
    assert.deepEqual(requests.map(([path]) => new URLSearchParams(path.split('?')[1]).get('event')), ['rise', 'sit']);
    assert.deepEqual(page.windows.map((window) => [window.event, window.event_index, window.event_name]), [
      ['rise', 1, '上樓'], ['rise', 2, '上樓'], ['sit', 1, '下樓'], ['sit', 2, '下樓'],
    ]);
    assert.deepEqual(page.groupIndices(), [0, 1, 0, 1]);
    assert.equal(page.columnTitle('sit'), 'SIT · 下樓 · 2 WINDOWS');
    await page.deleteEpoch(page.windows[2], { disabled: false });
    assert.deepEqual(requests.at(-1), ['/preprocessing/sessions/stairs/labels/1?timestamp_ns=300&event=sit', 'DELETE']);
    assert.deepEqual(page.windows.map((window) => [window.event, window.event_index]), [
      ['rise', 1], ['rise', 2], ['sit', 1],
    ]);
    assert.equal(page.count.textContent, '2 RISE · 1 SIT WINDOWS');
    assert.equal(small.textContent, '2 UP · 1 DOWN');
  } finally {
    globalThis.confirm = originalConfirm;
  }
});
