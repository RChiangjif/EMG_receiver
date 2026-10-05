import { PluginVisualizationHost } from '/static/plugin_visualizations.js';

const ui = {
  ble: document.querySelector('#ble-state'),
  data: document.querySelector('#data-state'),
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
  reconnect: document.querySelector('#reconnect-button'),
  record: document.querySelector('#record-button'),
  waveformCanvases: [...document.querySelectorAll('[data-waveform-channel]')],
  accCanvas: document.querySelector('#acc-waveform'),
  accState: document.querySelector('#acc-state'),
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
const VISIBLE_WAVEFORM_POINTS = 1250;
const CHANNEL_NAMES = ['CH1', 'CH2', 'CH3', 'CH4'];
const CHANNEL_COLORS = ['#52d4a2', '#65a7ff', '#ffc857', '#d77dff'];
const ACC_COLORS = ['#ff6b6b', '#00ffaa', '#4d96ff'];
const BLE_LABELS = {
  idle: 'IDLE',
  connecting: 'CONNECTING',
  reconnecting: 'RECONNECTING',
  synchronizing: 'SYNCHRONIZING',
  connected: 'CONNECTED',
  disconnected: 'DISCONNECTED',
  sync_error: 'SYNC ERROR',
  stopped: 'STOPPED',
};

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
  const receiver = next.receiver;
  renderReceiverStatus(receiver, next.session.state);
  ui.session.textContent = next.session.state.toUpperCase();
  ui.samples.textContent = `${next.waveform.received_samples} SAMPLES`;
  const saturatedChannels = next.waveform.saturated_channels || [];
  if (saturatedChannels.length) {
    ui.warmup.textContent = `SIGNAL SATURATED · ${saturatedChannels.join(', ')} · CHECK ELECTRODES / ADC`;
  } else if (next.waveform.ready) {
    ui.warmup.textContent = 'WAVEFORM / TIME CALIBRATED';
  } else if (receiver.state === 'connected' && !receiver.protocol_ready) {
    ui.warmup.textContent = 'BLE CONNECTED · WAITING FOR TS01 EXG DATA';
  } else if (receiver.last_error) {
    ui.warmup.textContent = `NO EXG DATA · ${receiver.last_error}`;
  } else if (next.waveform.received_samples > 0) {
    ui.warmup.textContent = `COLLECTING 10 SECOND WARM-UP · ${next.waveform.received_samples} SAMPLES`;
  } else {
    ui.warmup.textContent = 'WAITING FOR EXG STREAM';
  }
  ui.warmup.classList.toggle('ready', next.waveform.ready && !saturatedChannels.length);
  ui.warmup.classList.toggle('warning', saturatedChannels.length > 0);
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

function renderReceiverStatus(receiver, sessionState) {
  ui.ble.textContent = BLE_LABELS[receiver.state] || receiver.state.toUpperCase();
  ui.ble.classList.toggle(
    'warning',
    ['reconnecting', 'disconnected', 'sync_error'].includes(receiver.state),
  );
  ui.data.textContent = receiver.protocol_ready ? 'STREAMING' : 'WAIT';
  ui.data.classList.toggle('warning', !receiver.protocol_ready);
  ui.sync.textContent = receiver.clock_ready ? 'LOCKED' : 'WAIT';
  ui.reconnect.textContent = receiver.state === 'reconnecting' ? 'RECONNECTING…' : 'RECONNECT';
  ui.reconnect.disabled = sessionState !== 'idle'
    || ['connecting', 'reconnecting', 'synchronizing'].includes(receiver.state);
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
  const visibleStart = -VISIBLE_WAVEFORM_SECONDS;
  const firstVisible = hasTimeAxis
    ? Math.max(0, times.findIndex((time) => time >= visibleStart))
    : 0;
  const visibleTimes = times.slice(firstVisible);
  const first = -VISIBLE_WAVEFORM_SECONDS;
  const last = 0;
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
      VISIBLE_WAVEFORM_POINTS,
    );
    return canvas;
  });
  drawAcceleration(waveform.acceleration);
}

function drawAcceleration(acceleration = {}) {
  const canvas = ui.accCanvas;
  const times = acceleration.time_s || [];
  const firstVisible = times.length >= 2
    ? Math.max(0, times.findIndex((time) => time >= -VISIBLE_WAVEFORM_SECONDS))
    : 0;
  const visibleTimes = times.slice(firstVisible);
  const axes = ['X', 'Y', 'Z'].map((name) => {
    const values = acceleration.axes?.[name] || [];
    return values.length === times.length
      ? values.slice(firstVisible)
      : values.slice(Math.max(0, values.length - visibleTimes.length));
  });
  ui.accState.textContent = acceleration.available
    ? `${acceleration.received_samples} SAMPLES · X / Y / Z`
    : 'WAITING FOR ACC PACKETS';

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
    context.fillText((-VISIBLE_WAVEFORM_SECONDS + step).toFixed(1), x - 10 * ratio, height - 9 * ratio);
  }
  context.beginPath();
  context.moveTo(plotLeft, centerY);
  context.lineTo(plotRight, centerY);
  context.stroke();
  ['X', 'Y', 'Z'].forEach((name, index) => {
    context.fillStyle = ACC_COLORS[index];
    context.font = `700 ${11 * ratio}px ui-monospace, monospace`;
    context.fillText(name, 7 * ratio, plotTop + (13 + index * 15) * ratio);
    const values = axes[index];
    if (values.length < 2) return;
    context.strokeStyle = ACC_COLORS[index];
    context.lineWidth = ratio;
    context.beginPath();
    const missing = Math.max(0, 250 - values.length);
    values.forEach((value, valueIndex) => {
      const x = plotLeft + (missing + valueIndex) * plotWidth / 249;
      const amplitude = Math.max(1, (plotBottom - plotTop) / 2 - 6 * ratio);
      const y = centerY - Math.max(-2000, Math.min(2000, value)) / 2000 * amplitude;
      if (valueIndex === 0) context.moveTo(x, y); else context.lineTo(x, y);
    });
    context.stroke();
  });
  context.fillStyle = '#8d98a3';
  context.font = `${10 * ratio}px ui-monospace, monospace`;
  context.fillText('TIME (S)', plotRight - 50 * ratio, height - 9 * ratio);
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
  horizontalPoints,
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
    const pointCount = Math.max(horizontalPoints, 2);
    const missingLeadingPoints = Math.max(0, pointCount - values.length);
    values.forEach((value, index) => {
      const x = plotLeft
        + (missingLeadingPoints + index) * plotWidth / (pointCount - 1);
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

ui.reconnect.addEventListener('click', async () => {
  ui.reconnect.disabled = true;
  ui.reconnect.textContent = 'RECONNECTING…';
  ui.ble.textContent = 'RECONNECTING';
  ui.ble.classList.add('warning');
  ui.data.textContent = 'WAIT';
  ui.sync.textContent = 'WAIT';
  try {
    await api('/ble/reconnect', { method: 'POST', body: '{}' });
    render(await api('/state'));
  } catch (error) {
    console.error('RECONNECT:', error);
    ui.reconnect.textContent = 'RETRY';
    ui.reconnect.disabled = false;
    ui.ble.textContent = 'RECONNECT FAILED';
    ui.ble.classList.add('warning');
    ui.warmup.textContent = `RECONNECT FAILED · ${error.message}`;
    ui.warmup.classList.remove('ready');
    ui.warmup.classList.add('warning');
  }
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
    else if (event.type === 'receiver.status') {
      if (state) {
        state = { ...state, receiver: { ...state.receiver, ...event.payload } };
        renderReceiverStatus(state.receiver, state.session.state);
        if (['connecting', 'reconnecting', 'synchronizing'].includes(state.receiver.state)) {
          ui.warmup.textContent = 'RECONNECTING · WAITING FOR EXG STREAM';
          ui.warmup.classList.remove('ready');
        }
      }
    }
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
