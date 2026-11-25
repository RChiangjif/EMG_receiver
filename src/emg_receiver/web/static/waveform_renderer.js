const CHANNEL_NAMES = ['CH1', 'CH2', 'CH3', 'CH4'];
const CHANNEL_COLORS = ['#52d4a2', '#65a7ff', '#ffc857', '#d77dff'];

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
    devicePixelRatio = () => globalThis.devicePixelRatio || 1,
    requestFrame,
    cancelFrame,
    isVisible,
    now = () => Date.now(),
    monotonicNow = () => globalThis.performance.now(),
    createPath = () => new globalThis.Path2D(),
  }) {
    this.store = store;
    this.waveformCanvases = waveformCanvases;
    this.devicePixelRatio = devicePixelRatio;
    this.now = now;
    this.monotonicNow = monotonicNow;
    this.createPath = createPath;
    this.metadata = { markers: [], saturated_channels: [] };
    this.reviewPlayheadMs = null;
    this._liveClock = null;
    this._backgrounds = new WeakMap();
    this._liveTraces = new WeakMap();
    this._recordedTraces = new WeakMap();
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
    this._liveClock = null;
    this._backgrounds = new WeakMap();
    this._liveTraces = new WeakMap();
    this._recordedTraces = new WeakMap();
  }

  setMetadata(metadata = {}) {
    this.metadata = metadata;
  }

  setReviewPlayhead(playheadMs) {
    this.reviewPlayheadMs = Number(playheadMs);
  }

  setLiveMode() {
    this.reviewPlayheadMs = null;
    this._liveClock = null;
    this._backgrounds = new WeakMap();
    this._liveTraces = new WeakMap();
    this._recordedTraces = new WeakMap();
  }

  liveTimeMs() {
    if (this.store?.latestExgTimestampNs != null) {
      const nowMs = this.monotonicNow();
      // Anchor once per stream to the host time at which the latest packet
      // arrived, not to its sample time: each new sample then starts left of
      // the right edge by its own transport delay and moves left from there.
      // Later packets and clock-fit corrections never move the time axis.
      this._liveClock ??= {
        sourceMs: this._timestampMs(
          this.store.latestExgHostArrivalNs ?? this.store.latestExgTimestampNs,
        ),
        arrivalMs: this.store.latestExgArrivalMs ?? nowMs,
      };
      return this._liveClock.sourceMs + nowMs - this._liveClock.arrivalMs;
    }
    return this.now();
  }

  timeRange(nowMs = this.liveTimeMs()) {
    if (Number.isFinite(this.reviewPlayheadMs)) {
      return { startMs: this.reviewPlayheadMs - 2500, endMs: this.reviewPlayheadMs + 2500 };
    }
    return { startMs: nowMs - 5000, endMs: nowMs };
  }

  start() { this.loop.start(); }

  stop() { this.loop.stop(); }

  reset() {
    this.store?.reset?.();
    this._liveClock = null;
    this._liveTraces = new WeakMap();
    this._recordedTraces = new WeakMap();
    for (const canvas of this.waveformCanvases.filter(Boolean)) {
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

  _displayTimestampNs(timestampRing, ordinal) {
    return timestampRing.at(ordinal);
  }

  _drawRing(context, geometry, ring, timestampRing, color, scale, nowMs, range = this.timeRange(nowMs)) {
    if (!ring || !timestampRing || ring.length < 2) return;
    const recorded = this.store.recorded;
    const ratio = this.devicePixelRatio();
    const amplitude = Math.max(1, (geometry.bottom - geometry.top) / 2 - 6 * ratio);
    let drawing = false;
    let previousTimestampNs = null;
    const sampleRate = this.store.exgSampleRate || (ring.capacity / this.store.windowSeconds);
    const expectedIntervalNs = BigInt(Math.round(
      1_000_000_000 / sampleRate,
    ));
    context.strokeStyle = color;
    context.lineWidth = ratio;
    context.beginPath();
    const { startMs, endMs } = range;
    const startNs = BigInt(Math.round(startMs * 1_000_000));
    const endNs = BigInt(Math.round(endMs * 1_000_000));
    const pixelsPerNs = geometry.plotWidth / (endMs - startMs) / 1_000_000;
    let first = 0;
    let last = ring.length;
    if (recorded && timestampRing === this.store.exgTimestampRing) {
      const lowerBound = (targetNs, includeEqual) => {
        let low = 0;
        let high = ring.length;
        while (low < high) {
          const middle = Math.floor((low + high) / 2);
          const timestampNs = timestampRing.at(middle);
          if (timestampNs < targetNs || (!includeEqual && timestampNs === targetNs)) {
            low = middle + 1;
          } else {
            high = middle;
          }
        }
        return low;
      };
      first = lowerBound(startNs, true);
      last = lowerBound(endNs, false);
    }
    for (let ordinal = first; ordinal < last; ordinal += 1) {
      const value = ring.at(ordinal);
      const timestampNs = timestampRing.at(ordinal);
      const valid = ring.isValidAt(ordinal)
        && timestampRing.isValidAt(ordinal)
        && Number.isFinite(value);
      const x = geometry.left + Number(timestampNs - startNs) * pixelsPerNs;
      const y = geometry.centerY
        - Math.max(-scale, Math.min(scale, value)) / scale * amplitude;
      const discontinuous = recorded && previousTimestampNs !== null
        && timestampNs - previousTimestampNs > expectedIntervalNs * 3n / 2n;
      if (!valid || (recorded && (x < geometry.left || x > geometry.right))) {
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

  _drawLiveRing(canvas, context, geometry, ring, color, scale, nowMs) {
    const key = `${this.store.latestExgSampleIndex}:${ring?.length ?? 0}:${geometry.width}:${geometry.height}:${this.devicePixelRatio()}:${color}:${scale}`;
    let cached = this._liveTraces.get(canvas);
    if (cached?.key !== key) {
      const path = this.createPath();
      this._drawRing({
        beginPath() {}, stroke() {},
        moveTo: (x, y) => path.moveTo(x, y),
        lineTo: (x, y) => path.lineTo(x, y),
      }, geometry, ring, this.store.exgTimestampRing, color, scale, nowMs);
      cached = { key, path, timeMs: nowMs };
      this._liveTraces.set(canvas, cached);
    }
    context.strokeStyle = color;
    context.lineWidth = this.devicePixelRatio();
    context.save();
    context.beginPath();
    context.rect(geometry.left, geometry.top, geometry.plotWidth, geometry.bottom - geometry.top);
    context.clip();
    // Reuse the path between packets, but move it with the continuous clock.
    context.translate((cached.timeMs - nowMs) / (this.store.windowSeconds * 1000) * geometry.plotWidth, 0);
    context.stroke(cached.path);
    context.restore();
  }

  _drawRecordedRing(canvas, context, geometry, ring, color, scale, nowMs) {
    const { startMs, endMs } = this.timeRange(nowMs);
    const windowMs = endMs - startMs;
    const cacheStartMs = Math.floor(startMs / windowMs) * windowMs;
    const height = geometry.bottom - geometry.top;
    const key = `${cacheStartMs}:${geometry.plotWidth}:${height}:${this.devicePixelRatio()}:${color}:${scale}`;
    let cached = this._recordedTraces.get(canvas);
    if (cached?.key !== key) {
      const image = canvas.ownerDocument.createElement('canvas');
      image.width = Math.ceil(geometry.plotWidth * 2);
      image.height = Math.ceil(height);
      this._drawRing(image.getContext('2d'), {
        left: 0, right: geometry.plotWidth * 2,
        top: 0, bottom: height, centerY: height / 2,
        plotWidth: geometry.plotWidth * 2,
      }, ring, this.store.exgTimestampRing, color, scale, nowMs, {
        startMs: cacheStartMs, endMs: cacheStartMs + windowMs * 2,
      });
      cached = { key, image };
      this._recordedTraces.set(canvas, cached);
    }
    // Each channel retains one strip spanning two visible windows. Advance
    // within that strip instead of rebuilding the immutable sample path.
    context.drawImage(
      cached.image,
      (startMs - cacheStartMs) / windowMs * geometry.plotWidth, 0,
      geometry.plotWidth, height,
      geometry.left, geometry.top, geometry.plotWidth, height,
    );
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
      const x = this._sourceX(geometry, this._displayTimestampNs(timestampRing, ordinal), nowMs);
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

  render(timestamp = this.liveTimeMs()) {
    const ratio = this.devicePixelRatio();
    this.waveformCanvases.forEach((canvas, index) => {
      const { context, geometry } = this._prepare(
        canvas,
        [{ text: CHANNEL_NAMES[index], color: CHANNEL_COLORS[index] }],
        ratio,
      );
      if (!this.store) return;
      const ring = this.store.exgRings.get(index);
      if (this.store.recorded) {
        this._drawRecordedRing(canvas, context, geometry, ring, CHANNEL_COLORS[index], 0.00045, timestamp);
      } else {
        this._drawLiveRing(
          canvas,
          context,
          geometry,
          ring,
          CHANNEL_COLORS[index],
          0.00045,
          timestamp,
        );
      }
      this._drawMarkers(
        context,
        geometry,
        ring,
        this.store.exgTimestampRing,
        timestamp,
        ratio,
      );
    });
  }
}
