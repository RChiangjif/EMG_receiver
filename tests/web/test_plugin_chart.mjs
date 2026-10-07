import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { dirname, resolve } from 'node:path';
import test from 'node:test';
import { fileURLToPath, pathToFileURL } from 'node:url';

import {
  appendTimelineSample,
  categoricalRuns,
  colorForLabel,
  createCategoricalTimeline,
  normalizePrediction,
} from '../../src/emg_receiver/web/static/plugin_chart.js';

class FakeContext {
  constructor() {
    this.clearCount = 0;
    this.fills = [];
    this.strokes = [];
    this.fillStyle = '';
    this.strokeStyle = '';
    this.lineWidth = 1;
    this.path = [];
  }

  clearRect() { this.clearCount += 1; }
  fillRect(x, y, width, height) {
    this.fills.push({ x, y, width, height, color: this.fillStyle });
  }
  beginPath() { this.path = []; }
  moveTo(x, y) { this.path.push({ x, y }); }
  lineTo(x, y) { this.path.push({ x, y }); }
  stroke() {
    this.strokes.push({
      color: this.strokeStyle,
      lineWidth: this.lineWidth,
      path: [...this.path],
    });
  }
  fillText() {}
}

class FakeElement {
  constructor(tagName, ownerDocument) {
    this.tagName = tagName.toUpperCase();
    this.ownerDocument = ownerDocument;
    this.children = [];
    this.parentNode = null;
    this.className = '';
    this.textContent = '';
    this.style = {};
    this.clientWidth = tagName === 'canvas' ? 500 : 0;
    this.clientHeight = tagName === 'canvas' ? 90 : 0;
    this.width = 0;
    this.height = 0;
    this.context = tagName === 'canvas' ? new FakeContext() : null;
  }

  append(...nodes) {
    nodes.forEach((node) => {
      this.children.push(node);
      node.parentNode = this;
    });
  }

  replaceChildren(...nodes) {
    this.children.forEach((node) => { node.parentNode = null; });
    this.children = [];
    this.append(...nodes);
  }

  getContext() { return this.context; }
}

class FakeDocument {
  constructor(clock = null) {
    this.defaultView = {
      devicePixelRatio: 2,
      addEventListener() {},
      removeEventListener() {},
      ...(clock ? {
        requestAnimationFrame: (callback) => clock.request(callback),
        cancelAnimationFrame: (id) => clock.cancel(id),
      } : {}),
    };
  }

  createElement(tagName) { return new FakeElement(tagName, this); }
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

function findByClass(root, className) {
  if (root.className === className) return root;
  for (const child of root.children) {
    const found = findByClass(child, className);
    if (found) return found;
  }
  return null;
}

test('normalizes timestamps labels and confidence without accepting non-finite values', () => {
  assert.deepEqual(
    normalizePrediction({ timestampNs: 1_500_000_000, label: ' paper ', confidence: 1.4 }),
    { timestampMs: 1500, label: 'PAPER', confidence: 1 },
  );
  assert.deepEqual(
    normalizePrediction({ timestampNs: Number.NaN, label: ' ', confidence: -0.2, nowMs: 321 }),
    { timestampMs: 321, label: 'UNKNOWN', confidence: 0 },
  );
  assert.deepEqual(
    normalizePrediction({ timestampNs: Infinity, label: null, confidence: '0.5', nowMs: 654 }),
    { timestampMs: 654, label: 'UNKNOWN', confidence: null },
  );
});

test('appends immutably sorts replaces equal timestamps and trims to five seconds', () => {
  const original = [
    { timestampMs: 9_000, label: 'NINE', confidence: null },
    { timestampMs: 3_999, label: 'OLD', confidence: null },
    { timestampMs: 7_000, label: 'SEVEN', confidence: null },
  ];
  const snapshot = structuredClone(original);

  const withReplacement = appendTimelineSample(
    original,
    { timestampMs: 7_000, label: 'REPLACED', confidence: 0.5 },
  );
  const result = appendTimelineSample(
    withReplacement,
    { timestampMs: 4_000, label: 'BOUNDARY', confidence: null },
  );

  assert.deepEqual(original, snapshot);
  assert.deepEqual(result.map((sample) => sample.timestampMs), [4_000, 7_000, 9_000]);
  assert.equal(result[1].label, 'REPLACED');
  assert.notEqual(result, original);
});

test('uses legacy hand-state colors and stable colors for arbitrary gestures', () => {
  assert.equal(colorForLabel('paper'), '#4D96FF');
  assert.equal(colorForLabel('STONE'), '#FF9F43');
  assert.equal(colorForLabel('unknown'), '#6B7280');
  assert.equal(colorForLabel('thumb up'), colorForLabel('THUMB UP'));
  assert.notEqual(colorForLabel('thumb up'), colorForLabel('victory'));
});

test('merges adjacent equal labels into categorical runs', () => {
  assert.deepEqual(categoricalRuns([
    { timestampMs: 100, label: 'open' },
    { timestampMs: 150, label: 'OPEN' },
    { timestampMs: 200, label: 'fist' },
    { timestampMs: 250, label: 'FIST' },
  ]), [
    { label: 'OPEN', firstTimestampMs: 100, lastTimestampMs: 150 },
    { label: 'FIST', firstTimestampMs: 200, lastTimestampMs: 250 },
  ]);
});

test('renders current prediction categorical bands and one legend entry per label', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const untouched = new FakeElement('aside', document);
  const chart = createCategoricalTimeline({
    root,
    title: 'HAND STATE',
    palette: { PAPER: '#4D96FF', STONE: '#FF9F43' },
    nowMs: () => 5_000,
  });

  chart.update({ timestampMs: 0, label: 'PAPER', confidence: 0.75 });
  chart.update({ timestampMs: 2_500, label: 'STONE', confidence: 0.8 });
  chart.update({ timestampMs: 5_000, label: 'PAPER', confidence: 0.9 });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  const current = findByClass(root, 'plugin-chart-current');
  const confidence = findByClass(root, 'plugin-chart-confidence');
  const legend = findByClass(root, 'plugin-chart-legend');
  assert.equal(current.textContent, 'PAPER');
  assert.equal(confidence.textContent, '90%');
  assert.equal(legend.children.length, 2);
  assert.equal(untouched.children.length, 0);
  const bands = canvas.context.fills.filter((item) => item.height > 10);
  assert.ok(bands.length >= 3);
  assert.ok(bands.some((item) => item.color === '#4D96FF'));
  assert.ok(bands.some((item) => item.color === '#FF9F43'));
  assert.ok(bands.every((item) => Number.isFinite(item.x) && item.width >= 0));
});

test('draws merged color bands on contiguous integer pixel boundaries', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({
    root,
    title: 'GESTURE',
    nowMs: () => 5_000,
  });

  chart.update({ timestampMs: 0, label: 'OPEN', confidence: 0.8 });
  chart.update({ timestampMs: 50, label: 'OPEN', confidence: 0.8 });
  chart.update({ timestampMs: 100, label: 'FIST', confidence: 0.9 });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  const latestDraw = canvas.context.fills.slice(-3);
  const bands = latestDraw.filter((item) => item.color !== '#151a20');
  assert.equal(bands.length, 2);
  assert.ok(bands.every((item) => Number.isInteger(item.x) && Number.isInteger(item.width)));
  assert.equal(bands[0].x + bands[0].width, bands[1].x);
});

test('uses the shared epoch clock as the right edge of every timeline', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({
    root,
    title: 'BODY STATE',
    nowMs: () => 6_000,
  });

  chart.update({ timestampMs: 1_000, label: 'STANDING', confidence: null });
  chart.update({ timestampMs: 5_000, label: 'SITTING', confidence: null });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  const bands = canvas.context.fills.slice(-3)
    .filter((item) => item.color !== '#151a20');
  assert.equal(bands[0].x, 24);
  assert.equal(bands[0].x + bands[0].width, 786);
  assert.ok(bands.at(-1).x + bands.at(-1).width < 976);
});

test('review clock centers the plugin timeline around its playhead', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({ root, title: 'BODY STATE', nowMs: () => 99_000 });
  chart.setReviewPlayhead(5_000);
  chart.update({ timestampMs: 2_500, label: 'SITTING', confidence: null });
  chart.update({ timestampMs: 5_000, label: 'STANDING', confidence: null });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  const bands = canvas.context.fills.filter((item) => item.color !== '#151a20');
  assert.equal(bands[0].x, 24);
  assert.equal(bands.at(-1).x, 500);
  chart.setLiveMode();
  chart.destroy();
});

test('does not extend a delayed observation through the current epoch edge', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({
    root,
    title: 'BODY STATE',
    nowMs: () => 6_000,
  });

  chart.update({ timestampMs: 3_000, label: 'SITTING', confidence: null });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  const band = canvas.context.fills.at(-1);
  assert.ok(band.x + band.width < 976);
});

test('advances categorical source-time positions between model events and cancels on destroy', () => {
  const clock = fakeAnimationClock();
  let epochMs = 5_000;
  const document = new FakeDocument(clock);
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({
    root,
    title: 'BODY STATE',
    nowMs: () => epochMs,
  });
  chart.update({ timestampMs: 5_000, label: 'STANDING', confidence: null });
  const canvas = findByClass(root, 'plugin-chart-canvas');
  const initialX = canvas.context.fills.at(-1).x;

  epochMs = 6_000;
  clock.step(16);
  const advancedX = canvas.context.fills.at(-1).x;

  assert.ok(advancedX < initialX);
  assert.equal(clock.callbacks.size, 1);
  chart.destroy();
  assert.equal(clock.callbacks.size, 0);
});

test('draws the recording start as a solid red line on the five-second timeline', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({
    root,
    title: 'GESTURE',
    nowMs: () => 5_000,
  });

  assert.equal(typeof chart.markRecordingStart, 'function');
  chart.markRecordingStart(2_500);
  chart.update({ timestampMs: 0, label: 'OPEN', confidence: 0.8 });
  chart.update({ timestampMs: 5_000, label: 'FIST', confidence: 0.9 });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  const redLines = canvas.context.strokes.filter((stroke) => stroke.color === '#ff5c5c');
  assert.deepEqual(redLines.at(-1), {
    color: '#ff5c5c',
    lineWidth: 4,
    path: [{ x: 500, y: 20 }, { x: 500, y: 136 }],
  });
});

test('MediaPipe visualization maps the recording event onto its chart timeline', async () => {
  const testDirectory = dirname(fileURLToPath(import.meta.url));
  const repository = resolve(testDirectory, '../..');
  const chartUrl = pathToFileURL(
    resolve(repository, 'src/emg_receiver/web/static/plugin_chart.js'),
  ).href;
  const frontendPath = resolve(
    repository,
    'src/emg_receiver/plugins/builtin/mediapipe_gesture/frontend.js',
  );
  const browserSource = await readFile(frontendPath, 'utf8');
  const executableSource = browserSource.replace(
    "'/static/plugin_chart.js?v=20261006-3'",
    JSON.stringify(chartUrl),
  );
  const frontend = await import(
    `data:text/javascript;base64,${Buffer.from(executableSource).toString('base64')}`
  );
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const visualization = frontend.createVisualization({
    root,
    plugin: { name: 'Camera MediaPipe' },
  });
  const nowNs = Date.now() * 1_000_000;

  visualization.onEvent({
    type: 'session.recording',
    payload: { started_epoch_ns: nowNs - 2_500_000_000 },
  });
  visualization.onEvent({
    type: 'plugin.result.mediapipe_gesture',
    timestamp_ns: nowNs,
    payload: { hand_detected: true, gesture: 'FIST', confidence: 0.9 },
  });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  assert.ok(canvas.context.strokes.some((stroke) => stroke.color === '#ff5c5c'));
});

test('body-state visualization shows legacy sitting and standing colors', async () => {
  const testDirectory = dirname(fileURLToPath(import.meta.url));
  const repository = resolve(testDirectory, '../..');
  const chartUrl = pathToFileURL(
    resolve(repository, 'src/emg_receiver/web/static/plugin_chart.js'),
  ).href;
  const frontendPath = resolve(
    repository,
    'src/emg_receiver/plugins/builtin/mediapipe_body_state/frontend.js',
  );
  const browserSource = await readFile(frontendPath, 'utf8');
  assert.doesNotMatch(browserSource, /PREPARE|SEAT_OFF|RISING/);
  const executableSource = browserSource.replace(
    "'/static/plugin_chart.js?v=20261006-3'",
    JSON.stringify(chartUrl),
  );
  const frontend = await import(
    `data:text/javascript;base64,${Buffer.from(executableSource).toString('base64')}`
  );
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const visualization = frontend.createVisualization({
    root,
    plugin: { name: 'Body State' },
  });

  const nowNs = Date.now() * 1_000_000;
  const states = [
    ['SITTING', '#4D6BFF'],
    ['STANDING', '#FF6B4A'],
  ];
  states.forEach(([state], index) => {
    visualization.onEvent({
      type: 'plugin.result.mediapipe_body_state',
      timestamp_ns: 1,
      payload: {
        timestamp_ns: nowNs - (states.length - 1 - index) * 1_000_000_000,
        state,
        pose_detected: true,
      },
    });
  });

  assert.equal(findByClass(root, 'plugin-chart-current').textContent, 'STANDING');
  const legend = findByClass(root, 'plugin-chart-legend');
  assert.deepEqual(
    legend.children.map((entry) => [
      entry.children[1].textContent,
      entry.children[0].style.backgroundColor,
    ]),
    states,
  );
});

test('EXG hand-state visualization shares the recording epoch marker', async () => {
  const testDirectory = dirname(fileURLToPath(import.meta.url));
  const repository = resolve(testDirectory, '../..');
  const chartUrl = pathToFileURL(
    resolve(repository, 'src/emg_receiver/web/static/plugin_chart.js'),
  ).href;
  const frontendPath = resolve(
    repository,
    'src/emg_receiver/plugins/builtin/emg_hand_state/frontend.js',
  );
  const browserSource = await readFile(frontendPath, 'utf8');
  const executableSource = browserSource.replace(
    "'/static/plugin_chart.js?v=20261006-3'",
    JSON.stringify(chartUrl),
  );
  const frontend = await import(
    `data:text/javascript;base64,${Buffer.from(executableSource).toString('base64')}`
  );
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const visualization = frontend.createVisualization({
    root,
    plugin: { name: 'EXG Paper / Stone' },
  });
  const nowNs = Date.now() * 1_000_000;

  visualization.onEvent({
    type: 'session.recording',
    payload: { started_epoch_ns: nowNs - 2_500_000_000 },
  });
  visualization.onEvent({
    type: 'plugin.result.emg_hand_state',
    timestamp_ns: 1,
    payload: { timestamp_ns: nowNs, state: 'stone', confidence: 0.9 },
  });

  const canvas = findByClass(root, 'plugin-chart-canvas');
  assert.ok(canvas.context.strokes.some((stroke) => stroke.color === '#ff5c5c'));
});

test('keeps summary on the newest retained sample when an expired event arrives late', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({ root, title: 'HAND STATE' });

  chart.update({ timestampMs: 10_000, label: 'PAPER', confidence: 0.9 });
  chart.update({ timestampMs: 0, label: 'STONE', confidence: 0.2 });

  assert.equal(findByClass(root, 'plugin-chart-current').textContent, 'PAPER');
  assert.equal(findByClass(root, 'plugin-chart-confidence').textContent, '90%');
});

test('legend contains only labels represented in the retained five-second history', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const chart = createCategoricalTimeline({ root, title: 'GESTURE' });

  for (let index = 0; index < 1_002; index += 1) {
    chart.update({ timestampMs: index * 6_000, label: `GESTURE ${index}`, confidence: null });
  }

  const legend = findByClass(root, 'plugin-chart-legend');
  assert.equal(legend.children.length, 1);
  assert.equal(legend.children[0].children[1].textContent, 'GESTURE 1001');
});

test('redraws on resize without losing history and stops after destroy', () => {
  const previousResizeObserver = globalThis.ResizeObserver;
  let observer;
  class FakeResizeObserver {
    constructor(callback) {
      this.callback = callback;
      this.disconnected = false;
      observer = this;
    }
    observe() {}
    disconnect() { this.disconnected = true; }
  }
  globalThis.ResizeObserver = FakeResizeObserver;
  try {
    const document = new FakeDocument();
    const root = new FakeElement('article', document);
    const chart = createCategoricalTimeline({ root, title: 'GESTURE' });
    chart.update({ timestampMs: 10_000, label: 'OPEN', confidence: null });
    chart.update({ timestampMs: 11_000, label: 'FIST', confidence: 0.5 });
    const canvas = findByClass(root, 'plugin-chart-canvas');
    const beforeResize = canvas.context.clearCount;

    observer.callback();

    assert.ok(canvas.context.clearCount > beforeResize);
    assert.equal(findByClass(root, 'plugin-chart-legend').children.length, 2);
    chart.destroy();
    const afterDestroy = canvas.context.clearCount;
    observer.callback();
    chart.update({ timestampMs: 12_000, label: 'VICTORY', confidence: 1 });
    assert.equal(observer.disconnected, true);
    assert.equal(canvas.context.clearCount, afterDestroy);
  } finally {
    globalThis.ResizeObserver = previousResizeObserver;
  }
});
