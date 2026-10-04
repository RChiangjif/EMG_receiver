import assert from 'node:assert/strict';
import test from 'node:test';

import {
  appendTimelineSample,
  colorForLabel,
  createCategoricalTimeline,
  normalizePrediction,
} from '../../src/emg_receiver/web/static/plugin_chart.js';

class FakeContext {
  constructor() {
    this.clearCount = 0;
    this.fills = [];
    this.fillStyle = '';
  }

  clearRect() { this.clearCount += 1; }
  fillRect(x, y, width, height) {
    this.fills.push({ x, y, width, height, color: this.fillStyle });
  }
  beginPath() {}
  moveTo() {}
  lineTo() {}
  stroke() {}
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
  constructor() {
    this.defaultView = {
      devicePixelRatio: 2,
      addEventListener() {},
      removeEventListener() {},
    };
  }

  createElement(tagName) { return new FakeElement(tagName, this); }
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

test('renders current prediction categorical bands and one legend entry per label', () => {
  const document = new FakeDocument();
  const root = new FakeElement('article', document);
  const untouched = new FakeElement('aside', document);
  const chart = createCategoricalTimeline({
    root,
    title: 'HAND STATE',
    palette: { PAPER: '#4D96FF', STONE: '#FF9F43' },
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
