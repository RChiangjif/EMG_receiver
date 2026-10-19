const CHANNEL_NAMES = ['CH1', 'CH2', 'CH3', 'CH4'];
const CHANNEL_COLORS = ['#52d4a2', '#65a7ff', '#ffc857', '#d77dff'];
const ACC_COLORS = ['#ff6b6b', '#00ffaa', '#4d96ff'];

export class FrameLoop {
  constructor({
    draw,
    requestFrame = (callback) => globalThis.requestAnimationFrame(callback),
    cancelFrame = (id) => globalThis.cancelAnimationFrame(id),
    isVisible = () => globalThis.document?.visibilityState !== 'hidden',
    targetFps = 60,
  }) {
    this.draw = draw;
    this.requestFrame = requestFrame;
    this.cancelFrame = cancelFrame;
    this.isVisible = isVisible;
    this.intervalMs = 1000 / targetFps;
    this.running = false;
    this.frameId = null;
    this.lastDrawMs = null;
    this.tick = this.tick.bind(this);
  }

  start() {
    if (this.running) return;
    this.running = true;
    this.frameId = this.requestFrame(this.tick);
  }

  stop() {
    if (!this.running) return;
    this.running = false;
    if (this.frameId !== null) this.cancelFrame(this.frameId);
    this.frameId = null;
    this.lastDrawMs = null;
  }

  tick(timestamp) {
    if (!this.running) return;
    if (!this.isVisible()) {
      this.lastDrawMs = null;
    } else if (
      this.lastDrawMs === null
      || timestamp - this.lastDrawMs >= this.intervalMs - 0.75
    ) {
      this.draw(timestamp);
      this.lastDrawMs = timestamp;
    }
    this.frameId = this.requestFrame(this.tick);
  }
}

function canvasGeometry(canvas, ratio) {
  const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
  const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const left = 48 * ratio;
  const right = width - 10 * ratio;
  const top = 6 * ratio;
  const bottom = height - 40 * ratio;
  return {
    width,
    height,
    left,
    right,
    top,
    bottom,
    plotWidth: Math.max(1, right - left),
    centerY: top + (bottom - top) / 2,
  };
}

function drawBackground(context, geometry, ratio, labels, review = false) {
  const { left, right, top, bottom, width, height, plotWidth, centerY } = geometry;
  context.clearRect(0, 0, width, height);
  context.strokeStyle = '#222a32';
  context.lineWidth = 1;
  const ticks = review ? [-2.5, -1, 0, 1, 2.5] : [-5, -4, -3, -2, -1, 0];
  for (const seconds of ticks) {
    const x = left + (seconds + (review ? 2.5 : 5)) / 5 * plotWidth;
    context.beginPath();
    context.moveTo(x, top);
    context.lineTo(x, bottom);
    context.stroke();
    context.fillStyle = '#8d98a3';
    context.font = `${15 * ratio}px ui-monospace, monospace`;
    const label = `${review && seconds > 0 ? '+' : ''}${seconds.toFixed(1)}`;
    context.textAlign = seconds === ticks.at(-1) ? 'right' : 'center';
    context.fillText(label, x, height - 22 * ratio);
  }
  context.textAlign = 'left';
  context.beginPath();
  context.moveTo(left, centerY);
  context.lineTo(right, centerY);
  context.stroke();
  labels.forEach(({ text, color, row = 0 }) => {
    context.fillStyle = color;
    context.font = `700 ${16.5 * ratio}px ui-monospace, monospace`;
    context.fillText(text, 7 * ratio, top + (13 + row * 15) * ratio);
  });
  context.fillStyle = '#8d98a3';
  context.font = `${15 * ratio}px ui-monospace, monospace`;
  context.textAlign = 'center';
  context.fillText(
    'TIME (S)',
    left + plotWidth / 2,
    height - 3 * ratio,
  );
  context.textAlign = 'left';
}

export class WaveformRenderer {
  constructor({
    store = null,
    waveformCanvases = [],
    accCanvas = null,
    accState = null,
    devicePixelRatio = () => globalThis.devicePixelRatio || 1,
    requestFrame,
    cancelFrame,
    isVisible,
    now = () => Date.now(),
  }) {
    this.store = store;
    this.waveformCanvases = waveformCanvases;
    this.accCanvas = accCanvas;
    this.accState = accState;
    this.devicePixelRatio = devicePixelRatio;
    this.now = now;
    this.metadata = { markers: [], saturated_channels: [] };
    this.reviewPlayheadMs = null;
    this._backgrounds = new WeakMap();
    this.loop = new FrameLoop({
      draw: () => this.render(),
      ...(requestFrame ? { requestFrame } : {}),
      ...(cancelFrame ? { cancelFrame } : {}),
      ...(isVisible ? { isVisible } : {}),
      targetFps: 60,
    });
  }

  setStore(store) {
    this.store = store;
    this._backgrounds = new WeakMap();
  }

  setMetadata(metadata = {}) {
    this.metadata = metadata;
  }

  setReviewPlayhead(playheadMs) {
    this.reviewPlayheadMs = Number(playheadMs);
  }

  setLiveMode() {
    this.reviewPlayheadMs = null;
    this._backgrounds = new WeakMap();
  }

  timeRange(nowMs = this.now()) {
    if (Number.isFinite(this.reviewPlayheadMs)) {
      return { startMs: this.reviewPlayheadMs - 2500, endMs: this.reviewPlayheadMs + 2500 };
    }
    return { startMs: nowMs - 5000, endMs: nowMs };
  }

  start() { this.loop.start(); }

  stop() { this.loop.stop(); }

  reset() {
    this.store?.reset?.();
    for (const canvas of [...this.waveformCanvases, this.accCanvas].filter(Boolean)) {
      canvas.getContext('2d').clearRect(0, 0, canvas.width, canvas.height);
    }
  }

  _background(canvas, labels, ratio) {
    const geometry = canvasGeometry(canvas, ratio);
    const review = Number.isFinite(this.reviewPlayheadMs);
    const key = `${geometry.width}:${geometry.height}:${review}:${labels.map((item) => item.text).join(':')}`;
    let cached = this._backgrounds.get(canvas);
    if (cached?.key === key) return { ...cached, geometry };
    const background = canvas.ownerDocument?.createElement?.('canvas');
    if (!background) return { background: null, geometry, key };
    background.width = geometry.width;
    background.height = geometry.height;
    drawBackground(background.getContext('2d'), geometry, ratio, labels, review);
    cached = { background, key };
    this._backgrounds.set(canvas, cached);
    return { ...cached, geometry };
  }

  _prepare(canvas, labels, ratio) {
    const context = canvas.getContext('2d');
    const { background, geometry } = this._background(canvas, labels, ratio);
    context.clearRect(0, 0, geometry.width, geometry.height);
    if (background) context.drawImage(background, 0, 0);
    else drawBackground(
      context,
      geometry,
      ratio,
      labels,
      Number.isFinite(this.reviewPlayheadMs),
    );
    return { context, geometry };
  }

  _timestampMs(timestampNs) {
    const timestampMs = Number(timestampNs / 1_000_000n)
      + Number(timestampNs % 1_000_000n) / 1_000_000;
    return timestampMs;
  }

  _sourceX(geometry, timestampNs, nowMs) {
    const { startMs, endMs } = this.timeRange(nowMs);
    const timestampMs = this._timestampMs(timestampNs);
    return geometry.left
      + (timestampMs - startMs) / (endMs - startMs) * geometry.plotWidth;
  }

  _drawRing(context, geometry, ring, timestampRing, color, scale, nowMs) {
    if (!ring || !timestampRing || ring.length < 2) return;
    const ratio = this.devicePixelRatio();
    const amplitude = Math.max(1, (geometry.bottom - geometry.top) / 2 - 6 * ratio);
    let drawing = false;
    let previousTimestampNs = null;
    const sampleRate = timestampRing === this.store.accTimestampRing
      ? this.store.accSampleRate
      : this.store.exgSampleRate;
    const expectedIntervalNs = BigInt(Math.round(
      1_000_000_000 / (sampleRate || (ring.capacity / this.store.windowSeconds)),
    ));
    context.strokeStyle = color;
    context.lineWidth = ratio;
    context.beginPath();
    let first = 0;
    let last = ring.length;
    if (this.store.recorded && timestampRing === this.store.exgTimestampRing) {
      const { startMs, endMs } = this.timeRange(nowMs);
      const lowerBound = (targetMs, includeEqual) => {
        let low = 0;
        let high = ring.length;
        while (low < high) {
          const middle = Math.floor((low + high) / 2);
          const timestampMs = this._timestampMs(timestampRing.at(middle));
          if (timestampMs < targetMs || (!includeEqual && timestampMs === targetMs)) {
            low = middle + 1;
          } else {
            high = middle;
          }
        }
        return low;
      };
      first = lowerBound(startMs, true);
      last = lowerBound(endMs, false);
    }
    for (let ordinal = first; ordinal < last; ordinal += 1) {
      const value = ring.at(ordinal);
      const timestampNs = timestampRing.at(ordinal);
      const valid = ring.isValidAt(ordinal)
        && timestampRing.isValidAt(ordinal)
        && Number.isFinite(value);
      const x = this._sourceX(geometry, timestampNs, nowMs);
      const y = geometry.centerY
        - Math.max(-scale, Math.min(scale, value)) / scale * amplitude;
      const discontinuous = previousTimestampNs !== null
        && timestampNs - previousTimestampNs > expectedIntervalNs * 3n / 2n;
      if (!valid || x < geometry.left || x > geometry.right) {
        drawing = false;
      } else if (!drawing || discontinuous) {
        context.moveTo(x, y);
        drawing = true;
      } else {
        context.lineTo(x, y);
      }
      previousTimestampNs = valid ? timestampNs : null;
    }
    context.stroke();
  }

  _drawMarkers(context, geometry, ring, timestampRing, nowMs, ratio) {
    if (!ring || this.store.latestExgSampleIndex === null) return;
    const firstIndex = this.store.latestExgSampleIndex - BigInt(ring.length - 1);
    for (const marker of this.metadata.markers || []) {
      let markerIndex;
      try { markerIndex = BigInt(marker.sample_index); } catch { continue; }
      const ordinal = Number(markerIndex - firstIndex);
      if (ordinal < 0 || ordinal >= timestampRing.length
        || !timestampRing.isValidAt(ordinal)) continue;
      const x = this._sourceX(geometry, timestampRing.at(ordinal), nowMs);
      if (x < geometry.left || x > geometry.right) continue;
      context.strokeStyle = marker.kind === 'calibrated' ? '#f2f4f5' : '#ff5c5c';
      context.fillStyle = context.strokeStyle;
      context.lineWidth = 2 * ratio;
      context.setLineDash(marker.kind === 'stop' ? [6 * ratio, 5 * ratio] : []);
      context.beginPath();
      context.moveTo(x, geometry.top);
      context.lineTo(x, geometry.bottom);
      context.stroke();
      context.setLineDash([]);
      context.font = `${16.5 * ratio}px ui-monospace, monospace`;
      context.fillText(
        String(marker.kind).toUpperCase(),
        Math.min(x + 5 * ratio, geometry.right - 82 * ratio),
        geometry.top + 13 * ratio,
      );
    }
  }

  render(timestamp = this.now()) {
    if (!this.store) return;
    const ratio = this.devicePixelRatio();
    this.waveformCanvases.forEach((canvas, index) => {
      const { context, geometry } = this._prepare(
        canvas,
        [{ text: CHANNEL_NAMES[index], color: CHANNEL_COLORS[index] }],
        ratio,
      );
      const ring = this.store.exgRings.get(index);
      this._drawRing(
        context,
        geometry,
        ring,
        this.store.exgTimestampRing,
        CHANNEL_COLORS[index],
        0.00045,
        timestamp,
      );
      this._drawMarkers(
        context,
        geometry,
        ring,
        this.store.exgTimestampRing,
        timestamp,
        ratio,
      );
    });
    if (!this.accCanvas) return;
    const labels = ['X', 'Y', 'Z'].map((text, row) => ({
      text, color: ACC_COLORS[row], row,
    }));
    const { context, geometry } = this._prepare(this.accCanvas, labels, ratio);
    this.store.accRings.forEach((ring, index) => {
      this._drawRing(
        context,
        geometry,
        ring,
        this.store.accTimestampRing,
        ACC_COLORS[index],
        2000,
        timestamp,
      );
    });
    if (this.accState) {
      this.accState.textContent = this.store.latestAccSampleIndex === null
        ? 'WAITING FOR ACC PACKETS'
        : `${this.store.latestAccSampleIndex + 1n} SAMPLES · X / Y / Z`;
    }
  }
}
