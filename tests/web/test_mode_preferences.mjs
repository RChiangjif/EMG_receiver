import assert from 'node:assert/strict';
import test from 'node:test';
import { ModePreferences } from '../../src/emg_receiver/web/static/mode_preferences.js';

test('mode options and playback positions survive a reload without overwriting other modes', () => {
  const values = new Map();
  const storage = {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
  };
  const preferences = new ModePreferences(storage);
  preferences.save('preprocessing', {
    sessions: ['recording-a'], pipeline: 'display_bandpass', signals: [],
    features: [{ name: 'mav', channel: 'CH2' }], camera_visible: false,
    preview: { session_key: 'recording-a', timestamp_ns: '123000000000', playhead_ns: 124000000000 },
  });
  preferences.save('review', {
    waveform_filter: { low_hz: 10, high_hz: 90 }, hip_angle: false,
    selection: { session_key: 'recording-b', playhead_ns: 456000000000 },
  });
  preferences.save('preprocessing', { camera_visible: true });

  const restored = new ModePreferences(storage);
  assert.deepEqual(restored.get('preprocessing').signals, []);
  assert.deepEqual(restored.get('preprocessing').features, [{ name: 'mav', channel: 'CH2' }]);
  assert.equal(restored.get('preprocessing').camera_visible, true);
  assert.equal(restored.get('preprocessing').preview.playhead_ns, 124000000000);
  assert.deepEqual(restored.get('review'), {
    waveform_filter: { low_hz: 10, high_hz: 90 }, hip_angle: false,
    selection: { session_key: 'recording-b', playhead_ns: 456000000000 },
  });
});
