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
