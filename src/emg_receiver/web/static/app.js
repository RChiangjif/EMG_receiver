import { PluginVisualizationHost } from '/static/plugin_visualizations.js';

const ui = {
  ble: document.querySelector('#ble-state'),
  sync: document.querySelector('#sync-state'),
  session: document.querySelector('#session-state'),
  samples: document.querySelector('#sample-count'),
  warmup: document.querySelector('#warmup'),
  plugins: document.querySelector('#plugins'),
  pluginVisualizations: document.querySelector('#plugin-visualizations'),
  cameraPanel: document.querySelector('#camera-panel'),
  camera: document.querySelector('#camera-preview'),
  cameraOverlay: document.querySelector('#camera-overlay'),
  cameraState: document.querySelector('#camera-state'),
  cameraPlaceholder: document.querySelector('#camera-placeholder'),
  record: document.querySelector('#record-button'),
  waveformCanvases: [...document.querySelectorAll('[data-waveform-channel]')],
  channelToggles: [...document.querySelectorAll('[data-channel-index]')],
};

const pluginVisualizations = new PluginVisualizationHost({
  container: ui.pluginVisualizations,
});

let state = null;
let cameraStreaming = false;
let cameraStatus = null;
let mediapipeStatus = null;
let latestGesture = null;
const VISIBLE_WAVEFORM_SECONDS = 5;
const CHANNEL_NAMES = ['CH1', 'CH2', 'CH3', 'CH4'];
const CHANNEL_COLORS = ['#52d4a2', '#65a7ff', '#ffc857', '#d77dff'];

const HAND_CONNECTIONS = [
  [0, 1], [1, 2], [2, 3], [3, 4],
  [0, 5], [5, 6], [6, 7], [7, 8],
  [5, 9], [9, 10], [10, 11], [11, 12],
  [9, 13], [13, 14], [14, 15], [15, 16],
  [13, 17], [17, 18], [18, 19], [19, 20], [0, 17],
];

async function api(path, options = {}) {
  const response = await fetch(`/api/v1${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!response.ok) {
    const error = await response.json().catch(() => ({ detail: response.statusText }));
    throw new Error(error.detail || response.statusText);
  }
  return response.json();
}

function render(next) {
  state = next;
  ui.ble.textContent = next.receiver.state === 'connected' ? 'CONNECTED' : 'CONNECTING';
  ui.sync.textContent = next.receiver.clock_ready ? 'LOCKED' : 'WAIT';
  ui.session.textContent = next.session.state.toUpperCase();
  ui.samples.textContent = `${next.waveform.received_samples} SAMPLES`;
  ui.warmup.textContent = next.waveform.ready ? 'WAVEFORM / TIME CALIBRATED' : 'COLLECTING 10 SECOND WARM-UP';
  ui.warmup.classList.toggle('ready', next.waveform.ready);
  ui.record.textContent = next.session.state === 'recording' ? 'STOP' : 'START';
  ui.record.disabled = !next.waveform.ready || !next.receiver.clock_ready;
  const enabledChannels = new Set(next.settings?.channels || []);
  ui.channelToggles.forEach((toggle) => {
    toggle.checked = enabledChannels.has(Number(toggle.dataset.channelIndex));
    toggle.disabled = next.session.state !== 'idle';
  });
  renderPlugins(next.plugins, next.session.state !== 'idle');
  void pluginVisualizations.reconcile(next.plugins);
  drawWaveform(next.waveform);
}

function renderPlugins(plugins, locked) {
  const selectable = plugins.filter((plugin) => plugin.id !== 'camera');
  ui.plugins.replaceChildren(...selectable.map((plugin) => {
    const row = document.createElement('div');
    row.className = 'plugin';
    const text = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = plugin.name;
    const detail = document.createElement('small');
    detail.textContent = plugin.dependencies.join(', ') || 'NO DEPENDENCIES';
    text.append(name, document.createElement('br'), detail);
    const control = document.createElement('button');
    control.textContent = plugin.state === 'running' ? 'DISABLE' : 'ENABLE';
    control.disabled = locked || ['loading', 'stopping'].includes(plugin.state);
    control.addEventListener('click', () => setPlugin(plugin.id, plugin.state !== 'running'));
    const status = document.createElement('span');
    status.className = `plugin-state ${plugin.state}`;
    status.textContent = plugin.state;
    row.append(text, control, status);
    return row;
  }));
  renderCamera(plugins);
}

function renderCamera(plugins) {
  const camera = plugins.find((item) => item.id === 'camera');
  const gesture = plugins.find((item) => item.id === 'mediapipe_gesture');
  const running = camera?.state === 'running';
  const metrics = ['CONNECTED'];
  if (cameraStatus?.fps) metrics.push(`VIEW ${cameraStatus.fps.toFixed(1)} FPS`);
  if (gesture?.state === 'running' && mediapipeStatus?.inference_fps) {
    metrics.push(`MP ${mediapipeStatus.inference_fps.toFixed(1)} FPS`);
    metrics.push(`${mediapipeStatus.hand_count} HANDS`);
  }
  ui.cameraState.textContent = running ? metrics.join(' · ') : 'CONNECTING';
  ui.cameraState.classList.toggle('warning', Boolean(cameraStatus?.low_fps));
  ui.cameraPlaceholder.hidden = running;
  ui.camera.hidden = !running;
  if (running && !cameraStreaming) {
    ui.camera.src = `/api/v1/camera/stream.mjpeg?t=${Date.now()}`;
  } else if (!running && cameraStreaming) {
    ui.camera.removeAttribute('src');
  }
  cameraStreaming = running;
  if (!running || gesture?.state !== 'running') {
    latestGesture = null;
    drawHandOverlay(null);
  }
}

function drawHandOverlay(observation) {
  const canvas = ui.cameraOverlay;
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
  const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const context = canvas.getContext('2d');
  context.clearRect(0, 0, width, height);
  const hands = observation?.hands?.length
    ? observation.hands
    : (observation?.hand_detected ? [observation] : []);
  hands.forEach((hand) => {
    if (hand.landmarks_xyz?.length < 63) return;
    const points = [];
    for (let index = 0; index < 21; index += 1) {
      points.push({
        x: hand.landmarks_xyz[index * 3] * width,
        y: hand.landmarks_xyz[index * 3 + 1] * height,
      });
    }
    context.strokeStyle = '#50dc50';
    context.lineWidth = 3 * ratio;
    HAND_CONNECTIONS.forEach(([start, end]) => {
      context.beginPath();
      context.moveTo(points[start].x, points[start].y);
      context.lineTo(points[end].x, points[end].y);
      context.stroke();
    });
    points.forEach((point) => {
      context.beginPath();
      context.arc(point.x, point.y, 4 * ratio, 0, Math.PI * 2);
      context.fillStyle = '#ff3333';
      context.fill();
      context.strokeStyle = '#ffffff';
      context.lineWidth = ratio;
      context.stroke();
    });
    const confidence = hand.confidence == null
      ? ''
      : ` ${Math.round(hand.confidence * 100)}%`;
    const handedness = hand.handedness || 'Hand';
    const label = `${handedness} | ${hand.gesture}${confidence}`;
    const labelX = Math.min(...points.map((point) => point.x));
    const labelY = Math.max(20 * ratio, Math.min(...points.map((point) => point.y)) - 10 * ratio);
    context.font = `700 ${14 * ratio}px ui-monospace, monospace`;
    context.lineWidth = 3 * ratio;
    context.strokeStyle = '#050607';
    context.strokeText(label, labelX, labelY);
    context.fillStyle = hand.gesture === 'FIST' ? '#ff5050' : '#52d4a2';
    context.fillText(label, labelX, labelY);
  });
}

function drawWaveform(waveform) {
  const times = waveform.time_s || [];
  const hasTimeAxis = times.length >= 2;
  const visibleStart = hasTimeAxis
    ? Math.max(times[0], times[times.length - 1] - VISIBLE_WAVEFORM_SECONDS)
    : -VISIBLE_WAVEFORM_SECONDS;
  const firstVisible = hasTimeAxis
    ? Math.max(0, times.findIndex((time) => time >= visibleStart))
    : 0;
  const visibleTimes = times.slice(firstVisible);
  const first = hasTimeAxis ? visibleTimes[0] : -VISIBLE_WAVEFORM_SECONDS;
  const last = hasTimeAxis ? visibleTimes[visibleTimes.length - 1] : 0;
  CHANNEL_NAMES.map((channelName, channelIndex) => {
    const canvas = ui.waveformCanvases[channelIndex];
    const allValues = waveform.channels?.[channelName] || [];
    const values = allValues.length === times.length
      ? allValues.slice(firstVisible)
      : allValues.slice(Math.max(0, allValues.length - visibleTimes.length));
    drawChannelWaveform(
      canvas,
      channelName,
      values,
      visibleTimes,
      first,
      last,
      waveform.markers || [],
      CHANNEL_COLORS[channelIndex],
    );
    return canvas;
  });
}

function drawChannelWaveform(
  canvas,
  channelName,
  values,
  visibleTimes,
  first,
  last,
  markers,
  color,
) {
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
  const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const context = canvas.getContext('2d');
  context.clearRect(0, 0, width, height);
  const plotLeft = 48 * ratio;
  const plotRight = width - 10 * ratio;
  const plotTop = 6 * ratio;
  const plotBottom = height - 25 * ratio;
  const plotWidth = Math.max(1, plotRight - plotLeft);
  const centerY = plotTop + (plotBottom - plotTop) / 2;

  context.strokeStyle = '#222a32';
  context.lineWidth = 1;
  for (let step = 0; step <= 5; step += 1) {
    const x = plotLeft + step * plotWidth / 5;
    context.beginPath();
    context.moveTo(x, plotTop);
    context.lineTo(x, plotBottom);
    context.stroke();
    context.fillStyle = '#8d98a3';
    context.font = `${10 * ratio}px ui-monospace, monospace`;
    context.fillText((first + step * (last - first) / 5).toFixed(1), x - 10 * ratio, height - 9 * ratio);
  }
  context.beginPath();
  context.moveTo(plotLeft, centerY);
  context.lineTo(plotRight, centerY);
  context.stroke();
  context.fillStyle = color;
  context.font = `700 ${11 * ratio}px ui-monospace, monospace`;
  context.fillText(channelName, 7 * ratio, plotTop + 13 * ratio);
  if (values.length >= 2) {
    context.strokeStyle = color;
    context.lineWidth = ratio;
    context.beginPath();
    const horizontalPoints = Math.max(visibleTimes.length, values.length, 2);
    const missingLeadingPoints = Math.max(0, horizontalPoints - values.length);
    values.forEach((value, index) => {
      const x = plotLeft
        + (missingLeadingPoints + index) * plotWidth / (horizontalPoints - 1);
      const amplitude = Math.max(1, (plotBottom - plotTop) / 2 - 6 * ratio);
      const y = centerY - value / 0.00045 * amplitude;
      if (index === 0) context.moveTo(x, y); else context.lineTo(x, y);
    });
    context.stroke();
  }
  context.fillStyle = '#8d98a3';
  context.font = `${10 * ratio}px ui-monospace, monospace`;
  context.fillText('TIME (S)', plotRight - 50 * ratio, height - 9 * ratio);
  drawMarkers(context, markers, first, last, plotLeft, plotRight, plotTop, plotBottom, ratio);
}

function drawMarkers(context, markers, first, last, left, right, top, bottom, ratio) {
  if (last <= first) return;
  markers.forEach((marker) => {
    const x = left + (marker.time_s - first) / (last - first) * (right - left);
    if (x < left || x > right) return;
    const calibrated = marker.kind === 'calibrated';
    context.strokeStyle = calibrated ? '#f2f4f5' : '#ff5c5c';
    context.fillStyle = context.strokeStyle;
    context.lineWidth = 2 * ratio;
    context.setLineDash(marker.kind === 'stop' ? [6 * ratio, 5 * ratio] : []);
    context.beginPath();
    context.moveTo(x, top);
    context.lineTo(x, bottom);
    context.stroke();
    context.setLineDash([]);
    context.font = `${11 * ratio}px ui-monospace, monospace`;
    context.fillText(marker.kind.toUpperCase(), Math.min(x + 5 * ratio, right - 82 * ratio), top + 13 * ratio);
  });
}

async function setPlugin(id, enabled) {
  try {
    await api(`/plugins/${id}/state`, { method: 'PUT', body: JSON.stringify({ enabled }) });
    render(await api('/state'));
  } catch (error) {
    console.error(`PLUGIN ${id}:`, error);
  }
}

async function updateChannelSelection() {
  const selectedChannels = ui.channelToggles
    .filter((toggle) => toggle.checked)
    .map((toggle) => Number(toggle.dataset.channelIndex));
  ui.channelToggles.forEach((toggle) => { toggle.disabled = true; });
  try {
    await api('/settings', {
      method: 'PATCH',
      body: JSON.stringify({ channels: selectedChannels }),
    });
    render(await api('/state'));
  } catch (error) {
    console.error('CHANNELS:', error);
    if (state) render(state);
  }
}

ui.channelToggles.forEach((toggle) => {
  toggle.addEventListener('change', updateChannelSelection);
});

ui.record.addEventListener('click', async () => {
  try {
    if (state.session.state === 'recording') {
      await api(`/sessions/${state.session.id}/stop`, { method: 'POST', body: '{}' });
    } else {
      await api('/sessions', { method: 'POST', body: '{}' });
    }
    render(await api('/state'));
  } catch (error) {
    console.error('SESSION:', error);
  }
});

function connectEvents() {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
  const socket = new WebSocket(`${protocol}://${location.host}/api/v1/events`);
  socket.onmessage = ({ data }) => {
    let event;
    try {
      event = JSON.parse(data);
    } catch (error) {
      console.error('EVENT:', error);
      return;
    }
    if (!event || typeof event.type !== 'string') return;
    pluginVisualizations.dispatch(event);
    if (event.type === 'state.snapshot') render(event.payload);
    else if (event.type === 'waveform.snapshot') drawWaveform(event.payload);
    else if (event.type === 'camera.status') {
      cameraStatus = event.payload;
      if (state) renderCamera(state.plugins);
    } else if (event.type === 'mediapipe.status') {
      mediapipeStatus = event.payload;
      if (state) renderCamera(state.plugins);
    } else if (event.type === 'plugin.result.mediapipe_gesture') {
      latestGesture = event.payload;
      drawHandOverlay(latestGesture);
      console.debug(event.type, event.payload);
    }
    else console.debug(event.type, event.payload);
  };
  socket.onclose = () => window.setTimeout(connectEvents, 1000);
}

render(await api('/state'));
connectEvents();
window.setInterval(async () => {
  try {
    render(await api('/state'));
  } catch (error) {
    console.error('STATE:', error);
  }
}, 500);
