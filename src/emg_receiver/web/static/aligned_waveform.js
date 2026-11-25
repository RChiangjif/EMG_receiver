export const SIGNAL_COLORS = {
  CH1: '#52d4a2', CH2: '#65b5ff', CH3: '#ffc857', CH4: '#c497ff',
  angle: '#f0f3f5', knee: '#ff9f5a', rise: '#ff5c5c', transition: '#ff9b9b',
};
export const EXG_CHANNELS = ['CH1', 'CH2', 'CH3', 'CH4'];
export const DEFAULT_EMG_RANGE = [-0.0004, 0.0004];
export const FEATURE_STYLES = {
  mav: { label: 'MAV', title: '平均絕對值 mean(abs(x))', dash: [7, 3] },
  rms: { label: 'RMS', title: '均方根 sqrt(mean(x²))', dash: [] },
  rmc: { label: 'RMC', title: '絕對值三次方的平均開三次方根 ∛mean(|x|³)', dash: [2, 3] },
};

function finite(value) {
  return value !== null && Number.isFinite(value);
}

function quantile(sorted, fraction) {
  const position = (sorted.length - 1) * fraction;
  const lower = Math.floor(position);
  const upper = Math.ceil(position);
  return sorted[lower] + (sorted[upper] - sorted[lower]) * (position - lower);
}

function selectedSignals(window, channels, features) {
  return [
    ...channels.map((channel) => window.channels[channel]),
    ...features.map(({ name, channel }) => window.features[name][channel]),
  ];
}

export function amplitudeRange(windows, channels = EXG_CHANNELS, coverage = 1, features = []) {
  let minimum = Infinity;
  let maximum = -Infinity;
  const values = [];
  for (const window of windows) {
    for (const signal of selectedSignals(window, channels, features)) {
      for (const value of signal || []) {
        if (!finite(value)) continue;
        minimum = Math.min(minimum, value);
        maximum = Math.max(maximum, value);
        if (coverage < 1) values.push(value);
      }
    }
  }
  if (!Number.isFinite(minimum)) return [-1, 1];
  if (coverage < 1) {
    values.sort((left, right) => left - right);
    const tail = (1 - coverage) / 2;
    minimum = quantile(values, tail);
    maximum = quantile(values, 1 - tail);
  }
  const padding = (maximum - minimum) * 0.05 || Math.abs(maximum) * 0.05 || 0.001;
  return [minimum - padding, maximum + padding];
}

export function zoomAmplitudeRange(range, factor) {
  const center = (range[0] + range[1]) / 2;
  const halfSpan = (range[1] - range[0]) / (2 * factor);
  return [center - halfSpan, center + halfSpan];
}

export function clippedSampleCount(window, channels, range, features = []) {
  let count = 0;
  for (const signal of selectedSignals(window, channels, features)) {
    for (const value of signal || []) {
      if (finite(value) && (value < range[0] || value > range[1])) count += 1;
    }
  }
  return count;
}

export function alignedGeometry(width, height, range, { start_seconds: start, end_seconds: end }) {
  const left = 62;
  const right = width - 42;
  const top = 20;
  const bottom = height - 30;
  return {
    left, right, top, bottom,
    x: (seconds) => left + (seconds - start) / (end - start) * (right - left),
    y: (value) => bottom - (value - range[0]) / (range[1] - range[0]) * (bottom - top),
    angleY: (degrees) => bottom - degrees / 180 * (bottom - top),
  };
}

function trace(context, times, values, x, y) {
  context.beginPath();
  let connected = false;
  for (let index = 0; index < times.length; index += 1) {
    if (!finite(values[index])) {
      connected = false;
      continue;
    }
    if (connected) context.lineTo(x(times[index]), y(values[index]));
    else context.moveTo(x(times[index]), y(values[index]));
    connected = true;
  }
  context.stroke();
}

function amplitudeLabel(value) {
  const magnitude = Math.abs(value);
  return magnitude && (magnitude < 0.001 || magnitude >= 10_000)
    ? value.toExponential(1) : Number(value.toPrecision(4)).toString();
}

export function drawAlignedWaveform(canvas, window, {
  range = amplitudeRange([window]),
  channels = EXG_CHANNELS,
  features = [],
  showAngle = true,
  showKnee = false,
  pixelRatio = globalThis.devicePixelRatio || 1,
} = {}) {
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  canvas.width = Math.round(width * pixelRatio);
  canvas.height = Math.round(height * pixelRatio);
  const context = canvas.getContext('2d');
  context.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
  context.fillStyle = '#07090b';
  context.fillRect(0, 0, width, height);
  const geometry = alignedGeometry(width, height, range, window);
  const { left, right, top, bottom, x, y, angleY } = geometry;
  context.font = '10px ui-monospace, monospace';
  context.lineWidth = 1;
  context.textBaseline = 'middle';
  for (let index = 0; index <= 4; index += 1) {
    const value = range[0] + (range[1] - range[0]) * index / 4;
    context.strokeStyle = '#20272e';
    context.beginPath(); context.moveTo(left, y(value)); context.lineTo(right, y(value)); context.stroke();
    context.fillStyle = '#8d98a3';
    context.textAlign = 'right';
    context.fillText(amplitudeLabel(value * 1000), left - 7, y(value));
  }
  for (let second = Math.ceil(window.start_seconds); second <= window.end_seconds; second += 1) {
    context.strokeStyle = '#20272e';
    context.beginPath(); context.moveTo(x(second), top); context.lineTo(x(second), bottom); context.stroke();
    context.fillStyle = second === 0 ? SIGNAL_COLORS.rise : '#8d98a3';
    context.textAlign = 'center';
    context.fillText(second === 0 ? 't = 0' : `${second > 0 ? '+' : ''}${second} s`, x(second), bottom + 16);
  }
  context.fillStyle = '#8d98a3';
  context.textAlign = 'left';
  context.fillText('mV', left, 9);
  if (showAngle || showKnee) {
    context.fillText('°', right + 7, 9);
    for (const angle of [0, 90, 180]) context.fillText(String(angle), right + 7, angleY(angle));
  }

  context.save();
  context.beginPath(); context.rect(left, top, right - left, bottom - top); context.clip();
  for (const channel of channels) {
    context.strokeStyle = SIGNAL_COLORS[channel];
    context.lineWidth = 1;
    trace(context, window.time_s, window.channels[channel], x, y);
  }
  for (const { name, channel } of features) {
    context.strokeStyle = SIGNAL_COLORS[channel];
    context.lineWidth = 2;
    context.setLineDash(FEATURE_STYLES[name].dash);
    trace(context, window.time_s, window.features[name][channel], x, y);
  }
  context.setLineDash([]);
  if (showAngle && finite(window.onset_hip_degrees)) {
    context.strokeStyle = '#3a444e';
    context.lineWidth = 1;
    context.setLineDash([2, 4]);
    context.beginPath();
    context.moveTo(left, angleY(window.onset_hip_degrees));
    context.lineTo(right, angleY(window.onset_hip_degrees));
    context.stroke();
    context.setLineDash([]);
  }
  if (showAngle) {
    context.strokeStyle = SIGNAL_COLORS.angle;
    context.lineWidth = 1.8;
    context.setLineDash([5, 3]);
    trace(context, window.hip_time_s, window.hip_angle, x, angleY);
    context.setLineDash([]);
  }
  if (showKnee && window.knee_angle) {
    context.strokeStyle = SIGNAL_COLORS.knee;
    context.lineWidth = 1.8;
    context.setLineDash([8, 3, 2, 3]);
    trace(context, window.hip_time_s, window.knee_angle, x, angleY);
    context.setLineDash([]);
  }
  if (finite(window.transition_s)) {
    context.strokeStyle = SIGNAL_COLORS.transition;
    context.lineWidth = 1.2;
    context.setLineDash([4, 3]);
    context.beginPath();
    context.moveTo(x(window.transition_s), top);
    context.lineTo(x(window.transition_s), bottom);
    context.stroke();
    context.setLineDash([]);
  }
  context.strokeStyle = SIGNAL_COLORS.rise;
  context.lineWidth = 1.5;
  context.beginPath(); context.moveTo(x(0), top); context.lineTo(x(0), bottom); context.stroke();
  context.restore();
  if (showAngle && finite(window.onset_hip_degrees)) {
    context.fillStyle = '#8d98a3';
    context.textAlign = 'left';
    context.fillText(`${window.onset_hip_degrees}`, right + 7, angleY(window.onset_hip_degrees));
  }
}
