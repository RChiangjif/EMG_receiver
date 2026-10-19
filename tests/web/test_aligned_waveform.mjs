import assert from 'node:assert/strict';
import test from 'node:test';
import {
  EXG_CHANNELS, SIGNAL_COLORS, alignedGeometry, amplitudeRange, clippedSampleCount,
  drawAlignedWaveform, zoomAmplitudeRange,
} from '../../src/emg_receiver/web/static/aligned_waveform.js';

test('the asymmetric five-second window puts the rise at 40 percent and keeps physical axes', () => {
  const geometry = alignedGeometry(604, 200, [-2, 2]);
  assert.equal(geometry.x(-2), geometry.left);
  assert.equal(geometry.x(3), geometry.right);
  assert.equal(geometry.x(0), geometry.left + 0.4 * (geometry.right - geometry.left));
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
  const context = {
    setTransform() {}, fillRect() {}, fillText(text) { labels.push(text); }, save() {}, restore() {}, clip() {}, rect() {},
    setLineDash() {}, beginPath() { path = []; },
    moveTo(x, y) { path.push(['move', x, y]); },
    lineTo(x, y) { path.push(['line', x, y]); },
    stroke() { strokes.push({ color: this.strokeStyle, path: [...path] }); },
  };
  const canvas = { clientWidth: 604, clientHeight: 200, getContext: () => context };
  const window = {
    time_s: [-2, 0, 1, 3],
    channels: Object.fromEntries(EXG_CHANNELS.map((channel) => [channel, [1, null, 2, 1]])),
    hip_time_s: [-2, 0, 3], hip_angle: [90, null, 180],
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
  assert.equal(onset.path[0][1], alignedGeometry(604, 200, [0, 2]).x(0));
  assert.equal(onset.path[0][1], onset.path[1][1]);

  labels.length = 0;
  drawAlignedWaveform(canvas, window, { range: [-0.00045, 0.00045], pixelRatio: 1 });
  assert.deepEqual(labels.slice(0, 5), ['-0.45', '-0.225', '0', '0.225', '0.45']);
});
