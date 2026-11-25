import assert from 'node:assert/strict';
import test from 'node:test';
import {
  DEFAULT_EMG_RANGE, EXG_CHANNELS, SIGNAL_COLORS, alignedGeometry, amplitudeRange, clippedSampleCount,
  drawAlignedWaveform, zoomAmplitudeRange,
} from '../../src/emg_receiver/web/static/aligned_waveform.js';

test('the asymmetric five-second window puts the rise at 20 percent and keeps physical axes', () => {
  const geometry = alignedGeometry(604, 200, [-2, 2], { start_seconds: -1, end_seconds: 4 });
  assert.equal(geometry.x(-1), geometry.left);
  assert.equal(geometry.x(4), geometry.right);
  assert.equal(geometry.x(0), geometry.left + 0.2 * (geometry.right - geometry.left));
  assert.equal(geometry.y(-2), geometry.bottom);
  assert.equal(geometry.y(2), geometry.top);
  assert.equal(geometry.angleY(0), geometry.bottom);
  assert.equal(geometry.angleY(180), geometry.top);
});

test('shared amplitude limits span all selected events and channels without treating missing data as zero', () => {
  const windows = [
    { channels: { CH1: [10, null, 20], CH2: [-30, 1] } },
    { channels: { CH1: [40, null], CH2: [-50, 1] } },
  ];
  assert.deepEqual(amplitudeRange(windows, ['CH1']), [8.5, 41.5]);
  assert.deepEqual(amplitudeRange(windows, ['CH1', 'CH2']), [-54.5, 44.5]);
  assert.deepEqual(amplitudeRange([{ channels: { CH1: [null, null] } }], ['CH1']), [-1, 1]);
});

test('focused scale fits the central 98 percent without changing or dropping spike samples', () => {
  const values = [-1000, ...Array.from({ length: 99 }, (_, index) => (index - 49) / 100), 1000];
  const original = [...values];
  const window = { channels: { CH1: values, CH2: [null, -9999, 9999] } };
  const focused = amplitudeRange([window], ['CH1'], 0.98);

  assert.ok(Math.abs(focused[0] + 0.539) < 1e-12);
  assert.ok(Math.abs(focused[1] - 0.539) < 1e-12);
  assert.equal(clippedSampleCount(window, ['CH1'], focused), 2);
  assert.deepEqual(values, original);
  assert.deepEqual(amplitudeRange([window], ['CH1']), [-1100, 1100]);
  assert.deepEqual(amplitudeRange([{ channels: { CH1: [null, null] } }], ['CH1'], 0.98), [-1, 1]);
});

test('fixed limits use ±0.4 mV and automatic limits include enabled statistics', () => {
  assert.deepEqual(DEFAULT_EMG_RANGE, [-0.0004, 0.0004]);
  const window = {
    channels: { CH1: [-0.0002, -0.0001] },
    features: { rms: { CH1: [0.00015, 0.0002], CH4: [0.2, 0.3] } },
  };
  const features = [{ name: 'rms', channel: 'CH1' }];
  const range = amplitudeRange([window], ['CH1'], 1, features);
  assert.ok(range[0] < -0.0002);
  assert.ok(range[1] > 0.0002);
  assert.ok(range[1] < 0.001, 'unchecked statistics must not change the range');
  const featuresOnly = amplitudeRange([window], [], 1, features);
  assert.ok(featuresOnly[0] > 0, 'statistics remain visible with the waveform unchecked');
  assert.ok(featuresOnly[1] > 0.0002);
  assert.equal(clippedSampleCount(window, [], [0, 0.00018], features), 1);
});

test('Y zoom narrows the range around its original center and reports hidden peaks', () => {
  assert.deepEqual(zoomAmplitudeRange([-2, 6], 4), [1, 3]);
  const window = { channels: { CH1: [null, -2, 1, 2, 3, 6] } };
  assert.equal(clippedSampleCount(window, ['CH1'], [1, 3]), 2);
  assert.equal(clippedSampleCount(window, ['CH1'], [-2, 6]), 0);
});

test('one canvas overlays four channels, hip angle with gaps, and the red onset line', () => {
  const strokes = [];
  const labels = [];
  let path = [];
  let dash = [];
  const context = {
    setTransform() {}, fillRect() {}, fillText(text) { labels.push(text); }, save() {}, restore() {}, clip() {}, rect() {},
    setLineDash(value) { dash = [...value]; }, beginPath() { path = []; },
    moveTo(x, y) { path.push(['move', x, y]); },
    lineTo(x, y) { path.push(['line', x, y]); },
    stroke() { strokes.push({ color: this.strokeStyle, path: [...path], dash, width: this.lineWidth }); },
  };
  const canvas = { clientWidth: 604, clientHeight: 200, getContext: () => context };
  const window = {
    start_seconds: -1, end_seconds: 4,
    time_s: [-1, 0, 1, 4],
    channels: Object.fromEntries(EXG_CHANNELS.map((channel) => [channel, [1, null, 2, 1]])),
    hip_time_s: [-1, 0, 4], hip_angle: [90, null, 180],
  };
  drawAlignedWaveform(canvas, window, { range: [0, 2], pixelRatio: 2 });
  assert.equal(canvas.width, 1208);
  assert.equal(canvas.height, 400);
  for (const channel of EXG_CHANNELS) {
    const signal = strokes.find((stroke) => stroke.color === SIGNAL_COLORS[channel]);
    assert.deepEqual(signal.path.map(([command]) => command), ['move', 'move', 'line']);
  }
  const angle = strokes.find((stroke) => stroke.color === SIGNAL_COLORS.angle);
  assert.deepEqual(angle.path.map(([command]) => command), ['move', 'move']);
  const onset = strokes.at(-1);
  assert.equal(onset.color, SIGNAL_COLORS.rise);
  assert.equal(onset.path[0][1], alignedGeometry(604, 200, [0, 2], window).x(0));
  assert.equal(onset.path[0][1], onset.path[1][1]);
  assert.deepEqual(labels.slice(5, 11), ['-1 s', 't = 0', '+1 s', '+2 s', '+3 s', '+4 s']);

  labels.length = 0;
  drawAlignedWaveform(canvas, window, { range: [-0.00045, 0.00045], pixelRatio: 1 });
  assert.deepEqual(labels.slice(0, 5), ['-0.45', '-0.225', '0', '0.225', '0.45']);

  strokes.length = 0;
  window.features = Object.fromEntries(['mav', 'rms', 'rmc'].map((name) => [name, {
    ...Object.fromEntries(EXG_CHANNELS.map((channel) => [channel, [null, 0.0001, 0.0002, 0.0001]])),
  }]));
  drawAlignedWaveform(canvas, window, {
    range: DEFAULT_EMG_RANGE, channels: ['CH1'],
    features: ['mav', 'rms', 'rmc'].map((name) => ({ name, channel: 'CH1' })), showAngle: false,
  });
  const channel = strokes.filter((stroke) => stroke.color === SIGNAL_COLORS.CH1);
  assert.deepEqual(channel.map((stroke) => stroke.dash), [[], [7, 3], [], [2, 3]]);
  assert.deepEqual(channel.map((stroke) => stroke.width), [1, 2, 2, 2]);
  assert.deepEqual(channel[1].path.map(([command]) => command), ['move', 'line', 'line']);
  assert.equal(strokes.some((stroke) => stroke.color === SIGNAL_COLORS.CH2), false);
  assert.equal(strokes.some((stroke) => stroke.color === SIGNAL_COLORS.angle), false);

  strokes.length = 0;
  drawAlignedWaveform(canvas, window, {
    range: DEFAULT_EMG_RANGE, channels: [], showAngle: false,
    features: [
      { name: 'mav', channel: 'CH1' }, { name: 'rms', channel: 'CH2' }, { name: 'rmc', channel: 'CH3' },
    ],
  });
  for (const [channel, dash] of [['CH1', [7, 3]], ['CH2', []], ['CH3', [2, 3]]]) {
    const signals = strokes.filter((stroke) => stroke.color === SIGNAL_COLORS[channel]);
    assert.equal(signals.length, 1);
    assert.equal(signals[0].width, 2);
    assert.deepEqual(signals[0].dash, dash);
  }
  assert.equal(strokes.some((stroke) => stroke.color === SIGNAL_COLORS.CH4), false);
});

test('sit windows mark the SITTING transition and the 160 degree onset threshold', () => {
  const strokes = [];
  const labels = [];
  let path = [];
  const context = {
    setTransform() {}, fillRect() {}, beginPath() { path = []; }, moveTo(x, y) { path.push([x, y]); },
    lineTo(x, y) { path.push([x, y]); }, stroke() { strokes.push({ color: this.strokeStyle, path }); },
    fillText(text) { labels.push(text); }, save() {}, restore() {}, rect() {}, clip() {}, setLineDash() {},
  };
  const canvas = { clientWidth: 604, clientHeight: 200, getContext: () => context };
  const window = {
    start_seconds: -1, end_seconds: 4, time_s: [], channels: {}, hip_time_s: [], hip_angle: [],
    transition_s: 0.5, onset_hip_degrees: 160,
  };
  drawAlignedWaveform(canvas, window, { channels: [], range: [-1, 1], pixelRatio: 1 });
  const geometry = alignedGeometry(604, 200, [-1, 1], window);
  const transition = strokes.find(({ color }) => color === SIGNAL_COLORS.transition);
  assert.deepEqual(transition.path.map(([x]) => x), [geometry.x(0.5), geometry.x(0.5)]);
  assert.ok(strokes.some(({ path: points }) => points.length === 2
    && points.every(([, y]) => y === geometry.angleY(160))));
  assert.ok(labels.includes('160'));
});

test('the knee angle is an optional dash-dot trace on the angle axis, sharing the pose clock', () => {
  const strokes = [];
  let path = [];
  let dash = [];
  const context = {
    setTransform() {}, fillRect() {}, fillText() {}, save() {}, restore() {}, clip() {}, rect() {},
    setLineDash(value) { dash = [...value]; }, beginPath() { path = []; },
    moveTo(x, y) { path.push(['move', x, y]); }, lineTo(x, y) { path.push(['line', x, y]); },
    stroke() { strokes.push({ color: this.strokeStyle, path: [...path], dash }); },
  };
  const canvas = { clientWidth: 604, clientHeight: 200, getContext: () => context };
  const window = {
    start_seconds: -1, end_seconds: 4, time_s: [], channels: {},
    hip_time_s: [-1, 0, 4], hip_angle: [170, 160, 175], knee_angle: [90, null, 180],
  };
  drawAlignedWaveform(canvas, window, { channels: [], range: [-1, 1], pixelRatio: 1 });
  assert.equal(strokes.some((stroke) => stroke.color === SIGNAL_COLORS.knee), false, 'off by default');
  drawAlignedWaveform(canvas, window, { channels: [], range: [-1, 1], pixelRatio: 1, showAngle: false, showKnee: true });
  const knee = strokes.find((stroke) => stroke.color === SIGNAL_COLORS.knee);
  assert.deepEqual(knee.dash, [8, 3, 2, 3]);
  const geometry = alignedGeometry(604, 200, [-1, 1], window);
  assert.deepEqual(knee.path, [['move', geometry.x(-1), geometry.angleY(90)], ['move', geometry.x(4), geometry.angleY(180)]]);
});
