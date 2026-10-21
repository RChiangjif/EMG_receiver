import assert from 'node:assert/strict';
import test from 'node:test';

import { PreprocessingPage } from '../../src/emg_receiver/web/static/preprocessing_page.js';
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
    pipeline: { value: 'raw' }, low: { value: 4 }, high: { value: 40 },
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
