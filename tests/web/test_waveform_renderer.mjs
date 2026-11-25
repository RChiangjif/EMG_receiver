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
    devicePixelRatio: () => 1,
  });

  renderer.reset();

  assert.equal(resets, 1);
  assert.equal(clears, 1);
});

test('rendering without a live stream replaces every recorded canvas with live axes', () => {
  const labels = [];
  let clears = 0;
  const canvases = Array.from({ length: 4 }, () => ({
    clientWidth: 800, clientHeight: 150,
    getContext: () => ({
      clearRect() { clears += 1; },
      beginPath() {}, moveTo() {}, lineTo() {}, stroke() {},
      fillText(text) { labels.push(text); },
    }),
  }));
  const renderer = new WaveformRenderer({
    waveformCanvases: canvases, devicePixelRatio: () => 1,
  });
  renderer.setReviewPlayhead(8_000);
  renderer.setStore({ recorded: true });
  renderer.setLiveMode();
  renderer.setStore(null);
  renderer.render();

  assert.ok(clears >= 4);
  assert.equal(labels.filter((label) => label === '-5.0').length, 4);
  assert.equal(labels.filter((label) => label === '0.0').length, 4);
  assert.equal(labels.includes('+2.5'), false);
  for (const channel of ['CH1', 'CH2', 'CH3', 'CH4']) assert.ok(labels.includes(channel));
});

test('recorded renderer positions every waveform sample from its source timestamp', () => {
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
      recorded: true,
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

test('live samples keep their source times without breaking at packet clock corrections', () => {
  const ring = new TypedRing(1250, Float32Array, Number.NaN);
  ring.append(new Float32Array([0.1, 0.2, 0.3]));
  const timestamps = new TypedRing(1250, BigInt64Array, 0n);
  timestamps.append(new BigInt64Array([1_000_000_000n, 1_004_000_000n, 1_012_000_000n]));
  const points = [];
  const context = {
    beginPath() {}, stroke() {},
    moveTo(x) { points.push(['move', Number(x.toFixed(8))]); },
    lineTo(x) { points.push(['line', Number(x.toFixed(8))]); },
  };
  const renderer = new WaveformRenderer({
    store: { windowSeconds: 5, exgSampleRate: 250 },
    devicePixelRatio: () => 1,
  });
  renderer._drawRing(context, {
    left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100,
  }, ring, timestamps, '#fff', 1, 1_012);

  assert.deepEqual(points, [['move', 99.76], ['line', 99.84], ['line', 100]]);
  assert.deepEqual([...timestamps.snapshot()], [1_000_000_000n, 1_004_000_000n, 1_012_000_000n]);
});

test('live positions a full five-second window on the time axis', () => {
  const ring = new TypedRing(1250, Float32Array, Number.NaN);
  ring.append(new Float32Array(1250).fill(0.1));
  const timestamps = new TypedRing(1250, BigInt64Array, 0n);
  timestamps.append(BigInt64Array.from({ length: 1250 }, (_, index) => 1_000_000_000n + BigInt(index) * 4_000_000n));
  const points = [];
  const renderer = new WaveformRenderer({
    store: { windowSeconds: 5, exgSampleRate: 250 }, devicePixelRatio: () => 1,
  });
  renderer._drawRing({
    beginPath() {}, stroke() {},
    moveTo(x) { points.push(Number(x.toFixed(8))); },
    lineTo(x) { points.push(Number(x.toFixed(8))); },
  }, {
    left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100,
  }, ring, timestamps, '#fff', 1, 5_996);

  assert.equal(points.length, 1250);
  assert.equal(points[0], 0.08);
  assert.equal(points.at(-1), 100);
});

test('live markers follow the same sampling positions as the waveform', () => {
  const ring = new TypedRing(1250, Float32Array, Number.NaN);
  ring.append(new Float32Array([0.1, 0.2, 0.3]));
  const timestamps = new TypedRing(1250, BigInt64Array, 0n);
  timestamps.append(new BigInt64Array([1_000_000_000n, 1_004_000_000n, 1_012_000_000n]));
  const positions = [];
  const renderer = new WaveformRenderer({
    store: { windowSeconds: 5, exgSampleRate: 250, latestExgSampleIndex: 2n },
  });
  renderer.setMetadata({ markers: [{ kind: 'start', sample_index: '0' }] });
  renderer._drawMarkers({
    setLineDash() {}, beginPath() {}, stroke() {}, fillText() {},
    moveTo(x) { positions.push(Number(x.toFixed(8))); },
    lineTo(x) { positions.push(Number(x.toFixed(8))); },
  }, {
    left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100,
  }, ring, timestamps, 1_012, 1);

  assert.deepEqual(positions, [99.76, 99.76]);
});

test('live rendering preserves explicit missing samples as gaps', () => {
  const ring = new TypedRing(1250, Float32Array, Number.NaN);
  ring.append(new Float32Array([0.1, 0.2]));
  ring.appendGap(1);
  ring.append(new Float32Array([0.3, 0.4]));
  const timestamps = new TypedRing(1250, BigInt64Array, 0n);
  timestamps.append(new BigInt64Array([1_000_000_000n, 1_004_000_000n]));
  timestamps.appendGap(1);
  timestamps.append(new BigInt64Array([1_016_000_000n, 1_020_000_000n]));
  const segments = [];
  const renderer = new WaveformRenderer({
    store: { windowSeconds: 5, exgSampleRate: 250 },
    devicePixelRatio: () => 1,
  });
  renderer._drawRing({
    beginPath() {}, stroke() {},
    moveTo() { segments.push('move'); }, lineTo() { segments.push('line'); },
  }, {
    left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100,
  }, ring, timestamps, '#fff', 1, 1_020);

  assert.deepEqual(segments, ['move', 'line', 'move', 'line']);
});

test('renderer switches between live right-edge and centered review time ranges', () => {
  const renderer = new WaveformRenderer({ store: { windowSeconds: 5 } });

  assert.deepEqual(renderer.timeRange(10_000), { startMs: 5_000, endMs: 10_000 });
  renderer.setReviewPlayhead(8_000);
  assert.deepEqual(renderer.timeRange(99_000), { startMs: 5_500, endMs: 10_500 });
  renderer.setLiveMode();
  assert.deepEqual(renderer.timeRange(12_000), { startMs: 7_000, endMs: 12_000 });
});

test('live time advances between packets independently of wall-clock changes', () => {
  let wallMs = 1_000_000;
  let arrivalClockMs = 2_000;
  const store = {
    latestExgTimestampNs: 10_000_000_000n,
    latestExgArrivalMs: arrivalClockMs,
  };
  const renderer = new WaveformRenderer({
    store, now: () => wallMs, monotonicNow: () => arrivalClockMs,
  });

  assert.deepEqual(renderer.timeRange(), { startMs: 5_000, endMs: 10_000 });
  wallMs -= 2_000_000;
  arrivalClockMs += 17;
  assert.deepEqual(renderer.timeRange(), { startMs: 5_017, endMs: 10_017 });
  assert.ok(Math.abs(renderer._sourceX({ left: 0, plotWidth: 100 }, 10_000_000_000n) - 99.66) < 1e-8);

  renderer.setReviewPlayhead(8_000);
  assert.deepEqual(renderer.timeRange(), { startMs: 5_500, endMs: 10_500 });
  store.latestExgTimestampNs = 30_000_000_000n;
  store.latestExgArrivalMs = arrivalClockMs;
  renderer.setLiveMode();
  assert.deepEqual(renderer.timeRange(), { startMs: 25_000, endMs: 30_000 });
});

test('live axis starts each sample left of the edge by its transport delay', () => {
  let clockMs = 2_000;
  const store = {
    // Newest sample was taken at 10.0 s but reached the host at 11.5 s.
    latestExgTimestampNs: 10_000_000_000n,
    latestExgHostArrivalNs: 11_500_000_000n,
    latestExgArrivalMs: clockMs,
  };
  const renderer = new WaveformRenderer({ store, monotonicNow: () => clockMs });
  const geometry = { left: 0, plotWidth: 100 };

  assert.deepEqual(renderer.timeRange(), { startMs: 6_500, endMs: 11_500 });
  // 1.5 s of delay on a 5 s window: 30% of the width left of the right edge.
  assert.equal(renderer._sourceX(geometry, 10_000_000_000n), 70);

  clockMs += 500;
  assert.equal(renderer._sourceX(geometry, 10_000_000_000n), 60);

  // A later packet with only 0.2 s of delay starts nearer the edge without
  // moving the axis or the samples already on screen.
  store.latestExgTimestampNs = 11_800_000_000n;
  store.latestExgHostArrivalNs = 12_000_000_000n;
  store.latestExgArrivalMs = clockMs;
  assert.equal(renderer._sourceX(geometry, 11_800_000_000n), 96);
  assert.equal(renderer._sourceX(geometry, 10_000_000_000n), 60);
});

test('live rendering uses the source clock after a stream reset or replacement', () => {
  const renderer = new WaveformRenderer({ now: () => 99_000, monotonicNow: () => 400 });
  assert.deepEqual(renderer.timeRange(), { startMs: 94_000, endMs: 99_000 });
  renderer.setStore({ latestExgTimestampNs: 0n, latestExgArrivalMs: 400 });
  assert.deepEqual(renderer.timeRange(), { startMs: -5_000, endMs: 0 });
  let renderTime;
  renderer.waveformCanvases = [{}];
  renderer.store.exgRings = new Map();
  renderer._prepare = () => ({});
  renderer._drawLiveRing = (...args) => { renderTime = args.at(-1); };
  renderer._drawMarkers = () => {};
  renderer.render();
  assert.equal(renderTime, 0);
  renderer.setStore(null);
  assert.deepEqual(renderer.timeRange(), { startMs: 94_000, endMs: 99_000 });
});

test('cached live traces move every frame without jumping when delayed packets arrive', () => {
  let clockMs = 0;
  const ring = new TypedRing(1250, Float32Array, Number.NaN);
  const timestamps = new TypedRing(1250, BigInt64Array, 0n);
  const store = {
    windowSeconds: 5, exgSampleRate: 250,
    latestExgTimestampNs: null, latestExgArrivalMs: null, latestExgSampleIndex: null,
    exgTimestampRing: timestamps,
  };
  const renderer = new WaveformRenderer({
    store, monotonicNow: () => clockMs, devicePixelRatio: () => 1,
    createPath: () => ({
      points: [],
      moveTo(x, y) { this.points.push([x, y]); },
      lineTo(x, y) { this.points.push([x, y]); },
    }),
  });
  const receive = (firstTimestampNs) => {
    ring.append(new Float32Array(13).fill(0.1));
    timestamps.append(BigInt64Array.from({ length: 13 }, (_, index) => firstTimestampNs + BigInt(index) * 4_000_000n));
    store.latestExgTimestampNs = firstTimestampNs + 48_000_000n;
    store.latestExgArrivalMs = clockMs;
    store.latestExgSampleIndex = BigInt(ring.length - 1);
  };
  const canvas = {};
  let translation = 0;
  const stack = [];
  const oldestSampleX = () => {
    const points = [];
    renderer._drawLiveRing(canvas, {
      beginPath() {}, rect() {}, clip() {},
      save() { stack.push(translation); },
      restore() { translation = stack.pop(); },
      translate(x) { translation += x; },
      stroke(path) { points.push(path.points[0][0] + translation); },
    }, {
      width: 100, height: 100,
      left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100,
    }, ring, '#fff', 1, renderer.liveTimeMs());
    return Number(points[0].toFixed(8));
  };

  receive(0n);
  assert.equal(oldestSampleX(), 99.04);
  clockMs = 1000 / 60;
  assert.equal(oldestSampleX(), 98.70666667);
  clockMs = 2000 / 60;
  assert.equal(oldestSampleX(), 98.37333333);
  clockMs = 80;
  assert.equal(oldestSampleX(), 97.44);
  receive(52_000_000n);
  assert.equal(oldestSampleX(), 97.44);
  clockMs = 85;
  assert.equal(oldestSampleX(), 97.34);
  receive(204_000_000n);
  assert.equal(oldestSampleX(), 97.34);
  clockMs = 500;
  assert.equal(oldestSampleX(), 89.04);
  assert.equal(translation, 0);
  assert.deepEqual([...timestamps.snapshot()].slice(0, 3), [0n, 4_000_000n, 8_000_000n]);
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

test('recorded playback reuses one bounded trace strip per channel and replaces it on seek or data change', () => {
  const store = { recorded: true, windowSeconds: 5 };
  const renderer = new WaveformRenderer({ store, devicePixelRatio: () => 1 });
  const ranges = [];
  renderer._drawRing = (...args) => ranges.push(args.at(-1));
  const images = [];
  const canvas = {
    ownerDocument: {
      createElement() {
        const image = { getContext: () => ({}) };
        images.push(image);
        return image;
      },
    },
  };
  const blits = [];
  const context = { drawImage: (...args) => blits.push(args) };
  const geometry = { left: 48, right: 548, top: 6, bottom: 110, centerY: 58, plotWidth: 500 };
  const draw = (time) => {
    renderer.setReviewPlayhead(time);
    renderer._drawRecordedRing(canvas, context, geometry, {}, '#fff', 1, 0);
  };

  draw(8_000);
  draw(8_017);
  draw(8_034);

  assert.deepEqual(ranges, [{ startMs: 5_000, endMs: 15_000 }]);
  assert.equal(images.length, 1);
  assert.equal(images[0].width, 1000);
  assert.equal(images[0].height, 104);
  assert.deepEqual(blits[0].slice(1), [50, 0, 500, 104, 48, 6, 500, 104]);
  assert.equal(blits[0][0], blits[2][0]);

  draw(13_000);
  assert.equal(images.length, 2);
  assert.equal(renderer._recordedTraces.get(canvas).image, images[1]);
  renderer.setStore({ ...store });
  draw(13_017);
  assert.equal(images.length, 3);
  assert.equal(renderer._recordedTraces.get(canvas).image, images[2]);
});

test('live reuses its trace until samples, size or stream change', () => {
  const ring = new TypedRing(1250, Float32Array, Number.NaN);
  ring.append(new Float32Array([0.1, 0.2, 0.3]));
  const timestamps = new TypedRing(1250, BigInt64Array, 0n);
  timestamps.append(new BigInt64Array([1_000_000_000n, 1_004_000_000n, 1_008_000_000n]));
  const store = {
    windowSeconds: 5, exgSampleRate: 250, latestExgSampleIndex: 2n,
    exgTimestampRing: timestamps,
  };
  const paths = [];
  const renderer = new WaveformRenderer({
    store, devicePixelRatio: () => 1,
    createPath() {
      const path = { points: [], moveTo(x, y) { this.points.push([x, y]); }, lineTo(x, y) { this.points.push([x, y]); } };
      paths.push(path);
      return path;
    },
  });
  const at = ring.at.bind(ring);
  let reads = 0;
  ring.at = ordinal => { reads++; return at(ordinal); };
  const canvas = {};
  const strokes = [];
  const context = {
    save() {}, restore() {}, beginPath() {}, rect() {}, clip() {}, translate() {},
    stroke: path => strokes.push(path),
  };
  const geometry = { width: 100, height: 100, left: 0, right: 100, top: 0, bottom: 100, centerY: 50, plotWidth: 100 };
  const draw = () => renderer._drawLiveRing(canvas, context, geometry, ring, '#fff', 1, 1_008);

  draw();
  draw();
  draw();
  assert.equal(reads, 3);
  assert.equal(paths.length, 1);
  assert.equal(strokes.length, 3);
  assert.ok(strokes.every(path => path === paths[0]));
  assert.equal(paths[0].points.length, 3);
  assert.equal(paths[0].points.at(-1)[0], 100);

  store.latestExgSampleIndex = 3n;
  draw();
  assert.equal(reads, 6);
  assert.equal(paths.length, 2);
  geometry.width = 200;
  geometry.right = 200;
  geometry.plotWidth = 200;
  draw();
  assert.equal(reads, 9);
  assert.equal(paths[2].points.at(-1)[0], 200);
  assert.equal(paths.length, 3);

  renderer.setStore({ ...store });
  draw();
  assert.equal(reads, 12);
  assert.equal(paths.length, 4);
  assert.notEqual(strokes.at(-1), strokes[0]);
});
