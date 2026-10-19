import assert from 'node:assert/strict';
import test from 'node:test';

import { TypedRing } from '../../src/emg_receiver/web/static/waveform_stream.js';
import { FrameLoop, WaveformRenderer } from '../../src/emg_receiver/web/static/waveform_renderer.js';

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

test('foreground loop targets 60 FPS without creating duplicate loops', () => {
  const clock = fakeAnimationClock();
  const frames = [];
  const loop = new FrameLoop({
    draw: (timestamp) => frames.push(timestamp),
    requestFrame: (callback) => clock.request(callback),
    cancelFrame: (id) => clock.cancel(id),
    isVisible: () => true,
    targetFps: 60,
  });

  loop.start();
  loop.start();
  assert.equal(clock.callbacks.size, 1);
  clock.step(0);
  clock.step(8);
  clock.step(17);
  clock.step(25);
  clock.step(34);

  assert.deepEqual(frames, [0, 17, 34]);
  loop.stop();
  assert.equal(clock.callbacks.size, 0);
});

test('sixty-hertz fractional timestamps are not accidentally halved', () => {
  const clock = fakeAnimationClock();
  const frames = [];
  const loop = new FrameLoop({
    draw: (timestamp) => frames.push(timestamp),
    requestFrame: (callback) => clock.request(callback),
    cancelFrame: (id) => clock.cancel(id),
    isVisible: () => true,
    targetFps: 60,
  });
  loop.start();
  clock.step(0);
  clock.step(16.6);
  clock.step(33.2);

  assert.deepEqual(frames, [0, 16.6, 33.2]);
});

test('hidden time does not create a catch-up burst', () => {
  const clock = fakeAnimationClock();
  let visible = true;
  const frames = [];
  const loop = new FrameLoop({
    draw: (timestamp) => frames.push(timestamp),
    requestFrame: (callback) => clock.request(callback),
    cancelFrame: (id) => clock.cancel(id),
    isVisible: () => visible,
  });
  loop.start();
  clock.step(0);
  visible = false;
  clock.step(1000);
  clock.step(2000);
  visible = true;
  clock.step(3000);

  assert.deepEqual(frames, [0, 3000]);
});

test('repainting never inserts or duplicates stored samples', () => {
  const clock = fakeAnimationClock();
  const store = {
    exgRings: new Map([[0, { length: 2 }]]),
  };
  const observedLengths = [];
  const loop = new FrameLoop({
    draw: () => observedLengths.push(store.exgRings.get(0).length),
    requestFrame: (callback) => clock.request(callback),
    cancelFrame: (id) => clock.cancel(id),
    isVisible: () => true,
  });
  loop.start();
  clock.step(0);
  clock.step(17);
  clock.step(34);

  assert.deepEqual(observedLengths, [2, 2, 2]);
  assert.equal(store.exgRings.get(0).length, 2);
});

test('renderer reset clears the store and canvases immediately', () => {
  let resets = 0;
  let clears = 0;
  const context = {
    clearRect() { clears += 1; },
  };
  const canvas = {
    width: 100,
    height: 50,
    clientWidth: 100,
    clientHeight: 50,
    getContext: () => context,
  };
  const renderer = new WaveformRenderer({
    store: { reset() { resets += 1; } },
    waveformCanvases: [canvas],
    accCanvas: canvas,
    devicePixelRatio: () => 1,
  });

  renderer.reset();

  assert.equal(resets, 1);
  assert.equal(clears, 2);
});

test('renderer positions every waveform sample from its source timestamp', () => {
  const ring = new TypedRing(10, Float32Array, Number.NaN);
  ring.append(new Float32Array([0.1, 0.2]));
  const timestamps = new TypedRing(10, BigInt64Array, 0n);
  timestamps.append(new BigInt64Array([0n, 3_000_000_000n]));
  const points = [];
  const context = {
    beginPath() {},
    moveTo(x) { points.push(x); },
    lineTo(x) { points.push(x); },
    stroke() {},
  };
  const renderer = new WaveformRenderer({
    store: {
      windowSeconds: 5,
      exgRings: new Map([[0, ring]]),
      exgTimestampRing: timestamps,
    },
    devicePixelRatio: () => 1,
  });
  renderer._drawRing(context, {
    left: 0,
    right: 100,
    top: 0,
    bottom: 100,
    centerY: 50,
    plotWidth: 100,
  }, ring, timestamps, '#fff', 1, 4_000);

  assert.deepEqual(points, [20, 80]);
});

test('renderer switches between live right-edge and centered review time ranges', () => {
  const renderer = new WaveformRenderer({ store: { windowSeconds: 5 } });

  assert.deepEqual(renderer.timeRange(10_000), { startMs: 5_000, endMs: 10_000 });
  renderer.setReviewPlayhead(8_000);
  assert.deepEqual(renderer.timeRange(99_000), { startMs: 5_500, endMs: 10_500 });
  renderer.setLiveMode();
  assert.deepEqual(renderer.timeRange(12_000), { startMs: 7_000, endMs: 12_000 });
});

test('review waveform moves right to left through zero with past left and future right', () => {
  const renderer = new WaveformRenderer({});
  const geometry = { left: 0, plotWidth: 100 };
  const timestamps = [2_500_000_000n, 5_000_000_000n, 7_500_000_000n];
  renderer.setReviewPlayhead(5_000);
  assert.deepEqual(timestamps.map((timestamp) => renderer._sourceX(geometry, timestamp, 99_000)), [0, 50, 100]);
  const positions = [4_000, 5_000, 6_000].map((playhead) => {
    renderer.setReviewPlayhead(playhead);
    return renderer._sourceX(geometry, 5_000_000_000n, 99_000);
  });
  assert.deepEqual(positions, [70, 50, 30]);
  renderer.setLiveMode();
  assert.deepEqual(timestamps.map((timestamp) => renderer._sourceX(geometry, timestamp, 7_500)), [0, 50, 100]);
});

test('review axis labels run from negative on the left through zero to positive on the right', () => {
  const labels = [];
  const context = {
    clearRect() {}, beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
    fillText(text, x) { labels.push({ text, x }); },
  };
  const canvas = { clientWidth: 800, clientHeight: 150, getContext: () => context };
  const renderer = new WaveformRenderer({ devicePixelRatio: () => 1 });
  renderer.setReviewPlayhead(5_000);
  renderer._prepare(canvas, [], 1);
  const positive = labels.find((label) => label.text === '+2.5');
  const zero = labels.find((label) => label.text === '0.0');
  const negative = labels.find((label) => label.text === '-2.5');
  assert.ok(negative.x < zero.x && zero.x < positive.x);
  labels.length = 0;
  renderer.setLiveMode();
  renderer._prepare(canvas, [], 1);
  assert.equal(labels[0].text, '-5.0');
  assert.equal(labels[5].text, '0.0');
});

test('advancing review playhead preserves cached static waveform backgrounds', () => {
  const renderer = new WaveformRenderer({ store: { windowSeconds: 5 } });
  const backgrounds = renderer._backgrounds;

  renderer.setReviewPlayhead(8_000);
  renderer.setReviewPlayhead(8_017);

  assert.equal(renderer._backgrounds, backgrounds);
});

test('recorded full-session ring uses sample rate rather than capacity for continuity', () => {
  const ring = new TypedRing(25_000, Float32Array, Number.NaN);
  ring.append(new Float32Array([0.1, 0.2]));
  const timestamps = new TypedRing(25_000, BigInt64Array, 0n);
  timestamps.append(new BigInt64Array([9_996_000_000n, 10_000_000_000n]));
  let lines = 0;
  const context = {
    beginPath() {}, moveTo() {}, lineTo() { lines += 1; }, stroke() {},
  };
  const renderer = new WaveformRenderer({
    store: { windowSeconds: 5, exgSampleRate: 250 },
    devicePixelRatio: () => 1,
  });
  renderer._drawRing(context, {
    left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100,
  }, ring, timestamps, '#fff', 1, 10_000);

  assert.equal(lines, 1);
});

test('recorded waveform only visits samples inside the centered five-second window', () => {
  const count = 20_000;
  const ring = new TypedRing(count, Float32Array, Number.NaN);
  ring.append(new Float32Array(count).fill(0.1));
  const timestamps = new TypedRing(count, BigInt64Array, 0n);
  timestamps.append(BigInt64Array.from({ length: count }, (_, index) => BigInt(index) * 4_000_000n));
  const originalAt = timestamps.at.bind(timestamps);
  let reads = 0;
  timestamps.at = (ordinal) => { reads += 1; return originalAt(ordinal); };
  let points = 0;
  const context = {
    beginPath() {}, moveTo() { points += 1; }, lineTo() { points += 1; }, stroke() {},
  };
  const renderer = new WaveformRenderer({
    store: {
      recorded: true, windowSeconds: 5, exgSampleRate: 250,
      exgTimestampRing: timestamps,
    },
    devicePixelRatio: () => 1,
  });
  renderer.setReviewPlayhead(20_000);
  renderer._drawRing(context, {
    left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100,
  }, ring, timestamps, '#fff', 1, 20_000);

  assert.equal(points, 1251);
  assert.ok(reads < 3000, `expected only visible samples, read ${reads}`);
});
