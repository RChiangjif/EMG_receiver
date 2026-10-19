const DEFAULT_PALETTE = Object.freeze({
  PAPER: '#4D96FF',
  STONE: '#FF9F43',
  UNKNOWN: '#6B7280',
});

function normalizedLabel(label) {
  if (typeof label !== 'string' || !label.trim()) return 'UNKNOWN';
  return label.trim().toUpperCase();
}

export function normalizePrediction({
  timestampNs,
  label,
  confidence,
  nowMs = Date.now(),
}) {
  const timestampMs = typeof timestampNs === 'number' && Number.isFinite(timestampNs)
    ? timestampNs / 1_000_000
    : nowMs;
  const normalizedConfidence = typeof confidence === 'number' && Number.isFinite(confidence)
    ? Math.max(0, Math.min(1, confidence))
    : null;
  return {
    timestampMs,
    label: normalizedLabel(label),
    confidence: normalizedConfidence,
  };
}

export function appendTimelineSample(samples, sample, windowMs = 5000) {
  const byTimestamp = new Map();
  (Array.isArray(samples) ? samples : []).forEach((item) => {
    if (Number.isFinite(item?.timestampMs)) byTimestamp.set(item.timestampMs, { ...item });
  });
  if (Number.isFinite(sample?.timestampMs)) {
    byTimestamp.set(sample.timestampMs, { ...sample });
  }
  const ordered = [...byTimestamp.values()]
    .sort((left, right) => left.timestampMs - right.timestampMs);
  if (!ordered.length) return ordered;
  const cutoff = ordered.at(-1).timestampMs - windowMs;
  return ordered.filter((item) => item.timestampMs >= cutoff);
}

export function colorForLabel(label, palette = {}) {
  const key = normalizedLabel(label);
  const colors = { ...DEFAULT_PALETTE };
  Object.entries(palette).forEach(([name, color]) => {
    colors[normalizedLabel(name)] = color;
  });
  if (colors[key]) return colors[key];
  let hash = 0;
  for (const character of key) {
    hash = (hash * 31 + character.codePointAt(0)) >>> 0;
  }
  return `hsl(${hash % 360} 62% 58%)`;
}

export function categoricalRuns(samples) {
  const runs = [];
  (Array.isArray(samples) ? samples : []).forEach((sample) => {
    if (!Number.isFinite(sample?.timestampMs)) return;
    const label = normalizedLabel(sample.label);
    const latest = runs.at(-1);
    if (latest?.label === label) {
      latest.lastTimestampMs = sample.timestampMs;
      return;
    }
    runs.push({
      label,
      firstTimestampMs: sample.timestampMs,
      lastTimestampMs: sample.timestampMs,
    });
  });
  return runs;
}

export function createCategoricalTimeline({
  root,
  title,
  palette = {},
  nowMs = () => Date.now(),
}) {
  if (!root?.ownerDocument) throw new TypeError('chart root is required');
  const document = root.ownerDocument;
  const heading = document.createElement('h3');
  heading.className = 'plugin-chart-title';
  heading.textContent = title || 'MODULE';
  const summary = document.createElement('div');
  summary.className = 'plugin-chart-summary';
  const current = document.createElement('strong');
  current.className = 'plugin-chart-current';
  current.textContent = 'UNKNOWN';
  const confidence = document.createElement('span');
  confidence.className = 'plugin-chart-confidence';
  confidence.textContent = '—';
  summary.append(current, confidence);
  const canvas = document.createElement('canvas');
  canvas.className = 'plugin-chart-canvas';
  const legend = document.createElement('div');
  legend.className = 'plugin-chart-legend';
  root.append(heading, summary, canvas, legend);

  const context = canvas.getContext('2d');
  const view = document.defaultView || globalThis;
  let samples = [];
  let recordingStartMs = null;
  let reviewPlayheadMs = null;
  let destroyed = false;
  let frameId = null;

  function renderLegend() {
    const labels = [...new Set(samples.map((sample) => sample.label))];
    const entries = labels.map((label) => {
      const entry = document.createElement('span');
      entry.className = 'plugin-chart-legend-entry';
      const swatch = document.createElement('i');
      swatch.className = 'plugin-chart-swatch';
      swatch.style.backgroundColor = colorForLabel(label, palette);
      const text = document.createElement('span');
      text.textContent = label;
      entry.append(swatch, text);
      return entry;
    });
    legend.replaceChildren(...entries);
  }

  function draw() {
    if (destroyed || !context) return;
    const ratio = view.devicePixelRatio || 1;
    const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
    const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    context.clearRect(0, 0, width, height);
    const left = 12 * ratio;
    const right = Math.max(left + 1, width - 12 * ratio);
    const top = 10 * ratio;
    const bottom = Math.max(top + 1, height - 22 * ratio);
    const plotWidth = right - left;
    context.fillStyle = '#151a20';
    context.fillRect(left, top, plotWidth, bottom - top);
    if (samples.length) {
      const end = Number.isFinite(reviewPlayheadMs) ? reviewPlayheadMs + 2500 : nowMs();
      const start = end - 5000;
      const runs = categoricalRuns(samples);
      runs.forEach((run, index) => {
        const next = runs[index + 1];
        const runStartMs = Math.max(start, run.firstTimestampMs);
        const runEndMs = Math.min(end, next?.firstTimestampMs ?? run.lastTimestampMs);
        if (runEndMs < start || runStartMs > end) return;
        const x = Math.round(
          left + (runStartMs - start) / 5000 * plotWidth,
        );
        const nextX = Math.round(
          left + (runEndMs - start) / 5000 * plotWidth,
        );
        context.fillStyle = colorForLabel(run.label, palette);
        context.fillRect(x, top, Math.max(1, nextX - x), bottom - top);
      });
    }
    const end = Number.isFinite(reviewPlayheadMs) ? reviewPlayheadMs + 2500 : nowMs();
    const start = end - 5000;
    if (recordingStartMs >= start && recordingStartMs <= end) {
      const markerX = left + (recordingStartMs - start) / 5000 * plotWidth;
      context.strokeStyle = '#ff5c5c';
      context.lineWidth = 2 * ratio;
      context.beginPath();
      context.moveTo(markerX, top);
      context.lineTo(markerX, bottom);
      context.stroke();
    }
    context.fillStyle = '#8d98a3';
    context.font = `${15 * ratio}px ui-monospace, monospace`;
    context.fillText(Number.isFinite(reviewPlayheadMs) ? '-2.5 S' : '-5 S', left, height - 7 * ratio);
    context.textAlign = 'right';
    context.fillText(Number.isFinite(reviewPlayheadMs) ? '+2.5 S' : 'NOW', right, height - 7 * ratio);
    context.textAlign = 'left';
  }

  function animate() {
    draw();
    frameId = view.requestAnimationFrame(animate);
  }

  function update(prediction) {
    if (destroyed) return;
    const sample = {
      timestampMs: Number.isFinite(prediction?.timestampMs)
        ? prediction.timestampMs
        : Date.now(),
      label: normalizedLabel(prediction?.label),
      confidence: typeof prediction?.confidence === 'number'
        && Number.isFinite(prediction.confidence)
        ? Math.max(0, Math.min(1, prediction.confidence))
        : null,
    };
    samples = appendTimelineSample(samples, sample);
    const latest = samples.at(-1);
    current.textContent = latest.label;
    confidence.textContent = latest.confidence === null
      ? '—'
      : `${Math.round(latest.confidence * 100)}%`;
    renderLegend();
    draw();
  }

  let observer = null;
  let resizeListener = null;
  if (typeof ResizeObserver === 'function') {
    observer = new ResizeObserver(draw);
    observer.observe(canvas);
  } else if (typeof view.addEventListener === 'function') {
    resizeListener = draw;
    view.addEventListener('resize', resizeListener);
  }
  draw();
  if (typeof view.requestAnimationFrame === 'function'
    && typeof view.cancelAnimationFrame === 'function') {
    frameId = view.requestAnimationFrame(animate);
  }

  return {
    update,
    setReviewPlayhead(playheadMs) {
      reviewPlayheadMs = Number(playheadMs);
      draw();
    },
    setLiveMode() {
      reviewPlayheadMs = null;
      draw();
    },
    markRecordingStart(timestampMs) {
      recordingStartMs = timestampMs;
      draw();
    },
    destroy() {
      if (destroyed) return;
      destroyed = true;
      if (frameId !== null) view.cancelAnimationFrame(frameId);
      frameId = null;
      if (observer) observer.disconnect();
      if (resizeListener && typeof view.removeEventListener === 'function') {
        view.removeEventListener('resize', resizeListener);
      }
    },
  };
}
