import { appendTimelineSample, categoricalRuns, normalizePrediction } from './plugin_chart.js';
import { nearestFrameIndex } from './review_timeline.js';

const CHANNELS = [
  { key: 'ch2_rms_mv', name: 'CH2', color: '#65a7ff', thresholdMv: 0.15 },
  { key: 'ch3_rms_mv', name: 'CH3', color: '#ffc857', thresholdMv: 0.25 },
];
const STATE_COLORS = { SITTING: '#4D6BFF', STANDING: '#FF6B4A' };

function chartSample(sample) {
  return {
    ...sample,
    ...normalizePrediction({ timestampNs: Number(sample.timestamp_ns), label: sample.state, confidence: null }),
  };
}

export function createBaselineChart({
  root,
  title = 'BASELINE · 4–40 Hz · 0.1 s RMS',
  nowMs = () => Date.now(),
  animate = true,
}) {
  const document = root.ownerDocument;
  const view = document.defaultView || globalThis;
  const heading = document.createElement('h3');
  heading.className = 'plugin-chart-title';
  heading.textContent = title;
  const summary = document.createElement('div');
  summary.className = 'plugin-chart-summary';
  const current = document.createElement('strong');
  current.className = 'plugin-chart-current';
  summary.append(current);
  const values = CHANNELS.map((channel) => {
    const output = document.createElement('output');
    output.className = `plugin-chart-confidence baseline-${channel.name.toLowerCase()}-rms`;
    output.style.color = channel.color;
    summary.append(output);
    return output;
  });
  const canvas = document.createElement('canvas');
  canvas.className = 'plugin-chart-canvas baseline-rms-canvas';
  canvas.setAttribute('aria-label', 'CH2 and CH3 RMS: time in seconds, RMS in mV; CH2 threshold 1.5 mV, CH3 threshold 2.5 mV');
  const legend = document.createElement('div');
  legend.className = 'plugin-chart-legend';
  for (const [label, color] of [
    ...Object.entries(STATE_COLORS),
    ...CHANNELS.map((channel) => [`${channel.name} RMS > ${channel.thresholdMv} mV`, channel.color]),
  ]) {
    const entry = document.createElement('span');
    entry.className = 'plugin-chart-legend-entry';
    const swatch = document.createElement('i');
    swatch.className = 'plugin-chart-swatch';
    swatch.style.backgroundColor = color;
    const text = document.createElement('span');
    text.textContent = label;
    entry.append(swatch, text);
    legend.append(entry);
  }
  root.append(heading, summary, canvas, legend);
  let samples = [];
  let playheadNs = null;
  let recordingStartNs = null;
  let frameId = null;
  let destroyed = false;

  function draw() {
    if (destroyed) return;
    const ratio = view.devicePixelRatio || 1;
    const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
    const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const context = canvas.getContext('2d');
    const left = 48 * ratio;
    const right = width - 10 * ratio;
    const top = 24 * ratio;
    const bottom = height - 40 * ratio;
    const review = playheadNs !== null;
    const endMs = review ? playheadNs / 1_000_000 + 2500 : nowMs();
    const startMs = endMs - 5000;
    const first = Math.max(0, nearestFrameIndex(samples, startMs * 1_000_000) - 1);
    const last = nearestFrameIndex(samples, endMs * 1_000_000) + 2;
    const visible = samples.slice(first, last);
    const points = visible.filter((sample) => sample.timestampMs >= startMs && sample.timestampMs <= endMs);
    let peak = 0;
    for (const sample of points) {
      for (const channel of CHANNELS) {
        if (Number.isFinite(sample[channel.key])) peak = Math.max(peak, sample[channel.key]);
      }
    }
    const maximum = Math.max(0.4, peak * 1.1, ...CHANNELS.map((channel) => channel.thresholdMv * 1.1));
    const x = (timestampMs) => left + (timestampMs - startMs) / 5000 * (right - left);
    const y = (rms) => top + (1 - rms / maximum) * (bottom - top);
    context.clearRect(0, 0, width, height);
    context.fillStyle = '#151a20';
    context.fillRect(0, 0, width, height);
    const runs = categoricalRuns(visible);
    context.globalAlpha = 0.18;
    runs.forEach((run, index) => {
      const start = Math.max(startMs, run.firstTimestampMs);
      const end = Math.min(endMs, runs[index + 1]?.firstTimestampMs ?? run.lastTimestampMs);
      if (start > end) return;
      context.fillStyle = STATE_COLORS[run.label] || '#6b7280';
      context.fillRect(x(start), top, Math.max(1, x(end) - x(start)), bottom - top);
    });
    context.globalAlpha = 1;
    context.font = `${12 * ratio}px ui-monospace, monospace`;
    context.fillStyle = '#8d98a3';
    context.fillText('RMS (mV)', 7 * ratio, 14 * ratio);
    for (const value of [0, ...CHANNELS.map((channel) => channel.thresholdMv), maximum]) {
      context.fillText(value.toFixed(2), 7 * ratio, y(value) + 4 * ratio);
    }
    context.lineWidth = ratio;
    context.setLineDash([5 * ratio, 4 * ratio]);
    for (const channel of CHANNELS) {
      context.strokeStyle = channel.color;
      context.beginPath(); context.moveTo(left, y(channel.thresholdMv)); context.lineTo(right, y(channel.thresholdMv)); context.stroke();
    }
    context.setLineDash([]);
    for (const channel of CHANNELS) {
      context.strokeStyle = channel.color;
      context.lineWidth = 2 * ratio;
      context.beginPath();
      let connected = false;
      for (const sample of points) {
        const value = sample[channel.key];
        if (!Number.isFinite(value)) {
          connected = false;
          continue;
        }
        if (connected) context.lineTo(x(sample.timestampMs), y(value));
        else context.moveTo(x(sample.timestampMs), y(value));
        connected = true;
      }
      context.stroke();
    }
    const marker = (timestampNs, color) => {
      if (timestampNs === null) return;
      const position = Number(timestampNs) / 1_000_000;
      if (position < startMs || position > endMs) return;
      context.strokeStyle = color;
      context.lineWidth = ratio;
      context.beginPath(); context.moveTo(x(position), top); context.lineTo(x(position), bottom); context.stroke();
    };
    marker(recordingStartNs, '#ff5c5c');
    if (review) marker(playheadNs, '#f2f4f5');
    const ticks = review ? [-2.5, -1, 0, 1, 2.5] : [-5, -4, -3, -2, -1, 0];
    context.fillStyle = '#8d98a3';
    for (const seconds of ticks) {
      const position = x(endMs + (seconds - (review ? 2.5 : 0)) * 1000);
      context.textAlign = seconds === ticks.at(-1) ? 'right' : 'center';
      context.fillText(`${seconds > 0 ? '+' : ''}${seconds}`, position, bottom + 18 * ratio);
    }
    context.textAlign = 'center';
    context.fillText('t (s)', (left + right) / 2, height - 3 * ratio);
    context.textAlign = 'left';
    const sample = samples[review ? nearestFrameIndex(samples, playheadNs) : samples.length - 1];
    current.textContent = sample?.label ?? 'UNKNOWN';
    CHANNELS.forEach((channel, index) => {
      const value = sample?.[channel.key];
      values[index].textContent = `${channel.name} RMS ${Number.isFinite(value) ? value.toFixed(3) : '—'} mV`;
    });
  }

  function tick() {
    draw();
    frameId = view.requestAnimationFrame(tick);
  }

  const observer = typeof ResizeObserver === 'function' ? new ResizeObserver(draw) : null;
  observer?.observe(canvas);
  view.addEventListener?.('resize', draw);
  draw();
  if (animate) frameId = view.requestAnimationFrame(tick);

  return {
    update(sample) {
      samples = appendTimelineSample(samples, chartSample(sample));
      draw();
    },
    setSamples(rows) {
      samples = rows.map(chartSample).sort((left, right) => left.timestampMs - right.timestampMs);
      draw();
    },
    setReviewPlayhead(timestampNs) {
      playheadNs = Number(timestampNs);
      draw();
    },
    markRecordingStart(timestampNs) {
      recordingStartNs = Number(timestampNs);
      draw();
    },
    destroy() {
      destroyed = true;
      if (frameId !== null) view.cancelAnimationFrame(frameId);
      observer?.disconnect();
      view.removeEventListener?.('resize', draw);
    },
  };
}
