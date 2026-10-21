import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import test from 'node:test';

function fixture() {
  const callbacks = new Map();
  let nextId = 0;
  const context = {
    paths: [], fills: [], texts: [], path: [], dash: [],
    clearRect() { this.paths = []; this.fills = []; this.texts = []; },
    fillRect(x, y, width, height) { this.fills.push({ x, y, width, height, color: this.fillStyle }); },
    fillText(text) { this.texts.push(text); },
    beginPath() { this.path = []; },
    moveTo(x, y) { this.path.push({ x, y }); },
    lineTo(x, y) { this.path.push({ x, y }); },
    setLineDash(dash) { this.dash = dash; },
    stroke() { this.paths.push({ color: this.strokeStyle, points: [...this.path], dash: [...this.dash] }); },
  };
  const document = {
    defaultView: {
      devicePixelRatio: 1,
      requestAnimationFrame(callback) { callbacks.set(++nextId, callback); return nextId; },
      cancelAnimationFrame(id) { callbacks.delete(id); },
      addEventListener() {}, removeEventListener() {},
    },
    createElement(tag) {
      return {
        tag, ownerDocument: document, children: [], textContent: '', style: {},
        className: '', clientWidth: 558, clientHeight: 228,
        append(...children) { this.children.push(...children); },
        replaceChildren(...children) { this.children = children; },
        setAttribute() {}, getContext() { return context; },
      };
    },
  };
  const root = document.createElement('article');
  const find = (className, element = root) => element.className.split(' ').includes(className)
    ? element : element.children.map((child) => find(className, child)).find(Boolean);
  return { root, context, callbacks, find };
}

async function frontend() {
  const source = await readFile(new URL('../../src/emg_receiver/plugins/builtin/baseline/frontend.js', import.meta.url), 'utf8');
  const executable = source.replace(/'\/static\/([^']+)'/g, (_match, filename) => (
    JSON.stringify(new URL(`../../src/emg_receiver/web/static/${filename}`, import.meta.url).href)
  ));
  return import(`data:text/javascript;base64,${Buffer.from(executable).toString('base64')}`);
}

test('baseline frontend plots and displays both RMS values from the same prediction as its state', async () => {
  const { createVisualization } = await frontend();
  const { root, context, callbacks, find } = fixture();
  const visualization = createVisualization({ root, plugin: { name: 'Baseline' } });
  try {
    const nowNs = Date.now() * 1_000_000;
    visualization.onEvent({
      type: 'plugin.result.baseline', timestamp_ns: nowNs + 60_000_000_000,
      payload: { timestamp_ns: nowNs - 1_000_000_000, state: 'STANDING', ch2_rms_mv: 0.3, ch3_rms_mv: 0.25 },
    });
    visualization.onEvent({
      type: 'plugin.result.baseline', timestamp_ns: nowNs + 60_000_000_000,
      payload: { timestamp_ns: nowNs, state: 'SITTING', ch2_rms_mv: 0.1, ch3_rms_mv: 0.35 },
    });
    assert.equal(find('plugin-chart-current').textContent, 'SITTING');
    assert.equal(find('baseline-ch2-rms').textContent, 'CH2 RMS 0.100 mV');
    assert.equal(find('baseline-ch3-rms').textContent, 'CH3 RMS 0.350 mV');
    const curves = context.paths.filter((path) => !path.dash.length && ['#65a7ff', '#ffc857'].includes(path.color));
    assert.equal(curves.length, 2);
    assert.equal(curves[0].points.length, 2);
    assert.deepEqual(curves[0].points.map((point) => point.x), curves[1].points.map((point) => point.x));
    assert.ok(curves[0].points[1].x > 540 && curves[0].points[1].x <= 548);
    assert.deepEqual(context.paths.filter((path) => path.dash.length).map((path) => ({
      color: path.color, y: Math.round(path.points[0].y),
    })), [
      { color: '#65a7ff', y: 99 },
      { color: '#ffc857', y: 39 },
    ]);
  } finally {
    visualization.destroy();
  }
  assert.equal(callbacks.size, 0);
});

test('Review plots recorded mV values and follows the playhead without changing recorded states', async () => {
  const { createBaselineChart } = await import('../../src/emg_receiver/web/static/baseline_chart.js');
  const { root, context, callbacks, find } = fixture();
  const chart = createBaselineChart({ root, animate: false });
  try {
    chart.setSamples([
      { timestamp_ns: 7_500_000_000, state: 'STANDING', ch2_rms_mv: 0.3, ch3_rms_mv: 0.1 },
      { timestamp_ns: 2_500_000_000, state: 'SITTING', ch2_rms_mv: 0.1, ch3_rms_mv: 0.3 },
      { timestamp_ns: 5_000_000_000, state: 'SITTING', ch2_rms_mv: 0.3, ch3_rms_mv: 0.3 },
    ]);
    chart.setReviewPlayhead(5_000_000_000);
    assert.equal(find('plugin-chart-current').textContent, 'SITTING');
    assert.equal(find('baseline-ch2-rms').textContent, 'CH2 RMS 0.300 mV');
    const pixels = (color) => context.paths.find((path) => path.color === color && !path.dash.length).points.map(({ x, y }) => ({
      x: Math.round(x), y: Math.round(y),
    }));
    assert.deepEqual(pixels('#65a7ff'), [
      { x: 48, y: 182 }, { x: 298, y: 170 }, { x: 548, y: 170 },
    ]);
    assert.deepEqual(pixels('#ffc857'), [
      { x: 48, y: 170 }, { x: 298, y: 170 }, { x: 548, y: 182 },
    ]);
    assert.equal(callbacks.size, 0);
    chart.setReviewPlayhead(7_500_000_000);
    assert.equal(find('plugin-chart-current').textContent, 'STANDING');
    assert.equal(find('baseline-ch3-rms').textContent, 'CH3 RMS 0.100 mV');
  } finally {
    chart.destroy();
  }
});

test('Live RMS history stays in its five second window and the recording marker uses the same axis', async () => {
  const { createBaselineChart } = await import('../../src/emg_receiver/web/static/baseline_chart.js');
  const { root, context, callbacks } = fixture();
  const chart = createBaselineChart({ root, nowMs: () => 6_000 });
  try {
    for (let seconds = 0; seconds <= 6; seconds += 1) {
      chart.update({ timestamp_ns: seconds * 1_000_000_000, state: 'SITTING', ch2_rms_mv: 0.1, ch3_rms_mv: 0.2 });
    }
    chart.markRecordingStart(3_500_000_000);
    const curve = context.paths.find((path) => path.color === '#65a7ff' && !path.dash.length);
    assert.equal(curve.points.length, 6);
    assert.equal(curve.points[0].x, 48);
    assert.equal(curve.points.at(-1).x, 548);
    assert.deepEqual(context.paths.find((path) => path.color === '#ff5c5c').points, [
      { x: 298, y: 24 }, { x: 298, y: 188 },
    ]);
  } finally {
    chart.destroy();
  }
  assert.equal(callbacks.size, 0);
});
