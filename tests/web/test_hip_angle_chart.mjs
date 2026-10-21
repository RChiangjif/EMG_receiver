import assert from 'node:assert/strict';
import test from 'node:test';
import { createHipAngleChart } from '../../src/emg_receiver/web/static/hip_angle_chart.js';

function fixture() {
  const callbacks = new Map();
  let nextId = 0;
  const contexts = [];
  function createContext() {
    const context = {
      textWrites: 0,
      texts: [], paths: [], fills: [], path: [],
      clearRect() { this.texts = []; this.paths = []; this.fills = []; },
      fillRect(...args) { this.fills.push(args); },
      fillText(text, x, y) { this.textWrites += 1; this.texts.push({ text, x, y }); },
      drawImage(image) {
        const source = image.getContext('2d');
        this.texts.push(...source.texts);
        this.paths.push(...source.paths);
        this.fills.push(...source.fills);
      },
      beginPath() { this.path = []; },
      moveTo(x, y) { this.path.push({ x, y }); },
      lineTo(x, y) { this.path.push({ x, y }); },
      stroke() { this.paths.push({ color: this.strokeStyle, points: [...this.path] }); },
    };
    contexts.push(context);
    return context;
  }
  const context = createContext();
  let mainCanvasCreated = false;
  const document = {
    defaultView: {
      devicePixelRatio: 1,
      requestAnimationFrame(callback) { callbacks.set(++nextId, callback); return nextId; },
      cancelAnimationFrame(id) { callbacks.delete(id); },
    },
    createElement(tag) {
      const canvasContext = tag === 'canvas' && mainCanvasCreated ? createContext() : context;
      if (tag === 'canvas') mainCanvasCreated = true;
      return {
        tag, ownerDocument: document, children: [], textContent: '',
        clientWidth: 558, clientHeight: 228,
        append(...children) { this.children.push(...children); },
        setAttribute() {},
        getContext() { return canvasContext; },
      };
    },
  };
  const root = document.createElement('article');
  return { root, context, contexts, callbacks, value: () => root.children[1].children[0].textContent };
}

test('Live hip chart displays a degree value with time and 0–180 degree axes', () => {
  const { root, context, callbacks, value } = fixture();
  const chart = createHipAngleChart({ root, nowMs: () => 5_000 });
  try {
    chart.update({ timestamp_ns: 0, hip_angle: 0 });
    chart.update({ timestamp_ns: 5_000_000_000, hip_angle: 180 });
    assert.equal(value(), '180.0°');
    assert.deepEqual(context.paths.find((path) => path.color === '#65a7ff').points, [
      { x: 48, y: 188 }, { x: 548, y: 30 },
    ]);
    const labels = context.texts.map((item) => item.text);
    for (const label of ['ANGLE (°)', '0', '90', '180', '-5', 't (s)']) {
      assert.ok(labels.includes(label));
    }
    assert.equal(callbacks.size, 1);
  } finally {
    chart.destroy();
  }
  assert.equal(callbacks.size, 0);
});

test('Review hip chart follows the playhead with negative ticks left and positive ticks right', () => {
  const { root, context, callbacks, value } = fixture();
  const chart = createHipAngleChart({ root, animate: false });
  try {
    chart.setSamples([
      { timestamp_ns: 2_500_000_000, hip_angle: 0 },
      { timestamp_ns: 5_000_000_000, hip_angle: 90 },
      { timestamp_ns: 7_500_000_000, hip_angle: 180 },
    ]);
    chart.setReviewPlayhead(5_000_000_000);
    assert.equal(value(), '90.0°');
    assert.deepEqual(context.paths.find((path) => path.color === '#65a7ff').points, [
      { x: 48, y: 188 }, { x: 298, y: 109 }, { x: 548, y: 30 },
    ]);
    assert.ok(context.texts.find((item) => item.text === '-2.5').x
      < context.texts.find((item) => item.text === '+2.5').x);
    chart.setReviewPlayhead(7_500_000_000);
    assert.equal(value(), '180.0°');
    assert.equal(callbacks.size, 0);
  } finally {
    chart.destroy();
  }
});

test('missing hip angle clears the value and does not draw a zero or join across the gap', () => {
  const { root, context, value } = fixture();
  const chart = createHipAngleChart({ root, animate: false, nowMs: () => 5_000 });
  try {
    chart.update({ timestamp_ns: 1_000_000_000, hip_angle: 90 });
    chart.update({ timestamp_ns: 2_000_000_000, hip_angle: null });
    assert.equal(value(), '—');
    chart.update({ timestamp_ns: 3_000_000_000, hip_angle: 0 });
    assert.equal(value(), '0.0°');
    assert.equal(context.paths.filter((path) => path.color === '#65a7ff').length, 2);
    chart.setSamples([]);
    assert.equal(value(), '—');
  } finally {
    chart.destroy();
  }
});

test('Live hip chart retains five seconds and places recording marker at the source time', () => {
  const { root, context } = fixture();
  const chart = createHipAngleChart({ root, animate: false, nowMs: () => 6_000 });
  try {
    for (let seconds = 0; seconds <= 6; seconds += 1) {
      chart.update({ timestamp_ns: seconds * 1_000_000_000, hip_angle: 90 });
    }
    chart.markRecordingStart(3_500_000_000);
    assert.equal(context.paths.find((path) => path.color === '#65a7ff').points.length, 6);
    assert.deepEqual(context.paths.find((path) => path.color === '#ff5c5c').points, [
      { x: 298, y: 30 }, { x: 298, y: 188 },
    ]);
  } finally {
    chart.destroy();
  }
});

test('advancing Review reuses axis labels until the canvas size changes', () => {
  const { root, contexts } = fixture();
  const chart = createHipAngleChart({ root, animate: false });
  try {
    chart.setReviewPlayhead(5_000_000_000);
    const writes = () => contexts.reduce((sum, context) => sum + context.textWrites, 0);
    const initial = writes();
    for (let index = 1; index <= 60; index += 1) {
      chart.setReviewPlayhead(5_000_000_000 + index * 16_666_667);
    }
    assert.equal(writes(), initial);
    root.children.at(-1).clientWidth = 700;
    chart.setReviewPlayhead(7_000_000_000);
    assert.ok(writes() > initial);
  } finally {
    chart.destroy();
  }
});
