import {
  hipAngleTimelineGeometry,
  nearestFrameIndex,
  timelineX,
} from './review_timeline.js';

export function createHipAngleChart({ root, title = 'HIP ANGLE', nowMs = () => Date.now(), animate = true }) {
  const document = root.ownerDocument;
  const view = document.defaultView || globalThis;
  const heading = document.createElement('h3');
  heading.className = 'plugin-chart-title';
  heading.textContent = title;
  const summary = document.createElement('div');
  summary.className = 'plugin-chart-summary';
  const current = document.createElement('output');
  current.className = 'plugin-chart-current';
  const description = document.createElement('span');
  description.className = 'plugin-chart-confidence';
  description.textContent = 'SHOULDER–HIP–KNEE · LEFT / RIGHT MEAN';
  summary.append(current, description);
  const canvas = document.createElement('canvas');
  canvas.className = 'plugin-chart-canvas hip-angle-canvas';
  canvas.setAttribute('aria-label', 'Hip angle: x = time (s), y = angle (0–180°)');
  root.append(heading, summary, canvas);
  let samples = [];
  let playheadNs = null;
  let recordingStartNs = null;
  let frameId = null;
  let destroyed = false;

  const background = document.createElement('canvas');
  let backgroundKey = null;

  function drawBackground(context, width, height, ratio, review, range, left, right, top, bottom) {
    context.fillStyle = '#151a20';
    context.fillRect(0, 0, width, height);
    context.font = `${15 * ratio}px ui-monospace, monospace`;
    context.lineWidth = ratio;
    context.strokeStyle = '#303a45';
    context.fillStyle = '#8d98a3';
    for (const angle of [0, 90, 180]) {
      const y = top + (1 - angle / 180) * range.height;
      context.beginPath(); context.moveTo(left, y); context.lineTo(right, y); context.stroke();
      context.fillText(String(angle), 12 * ratio, y + 3 * ratio);
    }
    context.fillText('ANGLE (°)', 7 * ratio, 15 * ratio);
    const ticks = review ? [-2.5, -1, 0, 1, 2.5] : [-5, -4, -3, -2, -1, 0];
    for (const seconds of ticks) {
      const x = left + (seconds + (review ? 2.5 : 5)) / 5 * range.width;
      context.beginPath(); context.moveTo(x, top); context.lineTo(x, bottom); context.stroke();
      context.textAlign = seconds === ticks.at(-1) ? 'right' : 'center';
      context.fillText(`${seconds > 0 ? '+' : ''}${seconds}`, x, bottom + 18 * ratio);
    }
    context.textAlign = 'center';
    context.fillText('t (s)', left + range.width / 2, height - 3 * ratio);
    context.textAlign = 'left';
  }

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
    const top = 30 * ratio;
    const bottom = height - 40 * ratio;
    const review = playheadNs !== null;
    const endNs = review ? playheadNs + 2_500_000_000 : nowMs() * 1_000_000;
    const range = {
      startNs: endNs - 5_000_000_000,
      endNs,
      width: right - left,
      height: bottom - top,
    };
    context.clearRect(0, 0, width, height);
    const key = `${width}:${height}:${ratio}:${review}`;
    if (backgroundKey !== key) {
      background.width = width;
      background.height = height;
      drawBackground(background.getContext('2d'), width, height, ratio, review, range, left, right, top, bottom);
      backgroundKey = key;
    }
    context.drawImage(background, 0, 0);
    context.strokeStyle = '#65a7ff';
    context.lineWidth = 2 * ratio;
    for (const segment of hipAngleTimelineGeometry(samples, range)) {
      context.beginPath();
      segment.forEach((point, index) => {
        const x = left + point.x;
        const y = top + point.y;
        if (index) context.lineTo(x, y); else context.moveTo(x, y);
      });
      context.stroke();
    }
    if (review) {
      const x = left + range.width / 2;
      context.strokeStyle = '#f2f4f5';
      context.lineWidth = ratio;
      context.beginPath(); context.moveTo(x, top); context.lineTo(x, bottom); context.stroke();
    }
    if (recordingStartNs !== null && recordingStartNs >= range.startNs && recordingStartNs <= endNs) {
      const x = left + timelineX(recordingStartNs, range);
      context.strokeStyle = '#ff5c5c';
      context.lineWidth = 2 * ratio;
      context.beginPath(); context.moveTo(x, top); context.lineTo(x, bottom); context.stroke();
    }
    const index = review ? nearestFrameIndex(samples, playheadNs) : samples.length - 1;
    const angle = samples[index]?.hip_angle;
    const value = angle == null ? '—' : `${Number(angle).toFixed(1)}°`;
    if (current.textContent !== value) current.textContent = value;
  }

  function tick() {
    draw();
    frameId = view.requestAnimationFrame(tick);
  }

  const resizeObserver = typeof ResizeObserver === 'function' ? new ResizeObserver(draw) : null;
  resizeObserver?.observe(canvas);
  draw();
  if (animate) frameId = view.requestAnimationFrame(tick);

  return {
    update(sample) {
      const cutoff = Number(sample.timestamp_ns) - 5_000_000_000;
      samples = [...samples, sample].filter((row) => Number(row.timestamp_ns) >= cutoff);
      draw();
    },
    setSamples(rows) {
      samples = rows;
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
      resizeObserver?.disconnect();
    },
  };
}
