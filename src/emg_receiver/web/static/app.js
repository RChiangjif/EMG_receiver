import { PluginVisualizationHost } from '/static/plugin_visualizations.js?v=20261006-1';
import { DevelopmentReloader } from '/static/development_reload.js?v=20261006-1';
import { DashboardStateStore } from '/static/dashboard_state.js?v=20261007-2';
import { createCameraOverlay } from '/static/camera_overlay.js?v=20261006-1';
import {
  OneShotDiagnostic,
  WaveformStreamStore,
  decodeWaveformFrame,
} from '/static/waveform_stream.js?v=20261006-5';
import { WaveformRenderer } from '/static/waveform_renderer.js?v=20261006-5';

const ui = {
  ble: document.querySelector('#ble-state'),
  data: document.querySelector('#data-state'),
  sync: document.querySelector('#sync-state'),
  session: document.querySelector('#session-state'),
  samples: document.querySelector('#sample-count'),
  warmup: document.querySelector('#warmup'),
  plugins: document.querySelector('#plugins'),
  waveformFilterForm: document.querySelector('#waveform-filter-form'),
  waveformFilterLow: document.querySelector('#waveform-filter-low'),
  waveformFilterHigh: document.querySelector('#waveform-filter-high'),
  waveformFilterApply: document.querySelector('#waveform-filter-apply'),
  waveformFilterStatus: document.querySelector('#waveform-filter-status'),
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
const waveformRenderer = new WaveformRenderer({
  waveformCanvases: ui.waveformCanvases,
  accCanvas: ui.accCanvas,
  accState: ui.accState,
});
const developmentReloader = new DevelopmentReloader(() => window.location.reload());
const dashboardStateStore = new DashboardStateStore(window.history);
const cameraOverlay = createCameraOverlay({ canvas: ui.cameraOverlay });

let state = null;
let waveformStore = null;
let cameraStreaming = false;
let cameraStatus = null;
let mediapipeStatus = null;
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
  if (developmentReloader.observe(next)) return;
  state = dashboardStateStore.replace(next);
  const receiver = next.receiver;
  renderReceiverStatus(receiver, next.session.state);
  ui.session.textContent = next.session.state.toUpperCase();
  renderWaveformMetadata(next.waveform, receiver);
  ui.record.textContent = next.session.state === 'recording' ? 'STOP' : 'START';
  ui.record.disabled = !next.waveform.ready || !next.receiver.protocol_ready;
  const enabledChannels = new Set(next.settings?.channels || []);
  ui.channelToggles.forEach((toggle) => {
    toggle.checked = enabledChannels.has(Number(toggle.dataset.channelIndex));
    toggle.disabled = next.session.state !== 'idle';
  });
  renderWaveformFilter(next.settings?.waveform_filter);
  renderPlugins(next.plugins, next.session.state !== 'idle');
  void pluginVisualizations.reconcile(next.plugins);
}

function renderWaveformMetadata(waveform, receiver) {
  ui.samples.textContent = `${waveform.received_samples} SAMPLES`;
  const saturatedChannels = waveform.saturated_channels || [];
  if (saturatedChannels.length) {
    ui.warmup.textContent = `SIGNAL SATURATED · ${saturatedChannels.join(', ')} · CHECK ELECTRODES / ADC`;
  } else if (waveform.ready) {
    ui.warmup.textContent = 'WAVEFORM / TIME CALIBRATED';
  } else if (receiver.state === 'connected' && !receiver.protocol_ready) {
    ui.warmup.textContent = 'BLE CONNECTED · WAITING FOR TS01 EXG DATA';
  } else if (receiver.last_error) {
    ui.warmup.textContent = `NO EXG DATA · ${receiver.last_error}`;
  } else if (waveform.received_samples > 0) {
    ui.warmup.textContent = `COLLECTING 10 SECOND WARM-UP · ${waveform.received_samples} SAMPLES`;
  } else {
    ui.warmup.textContent = 'WAITING FOR EXG STREAM';
  }
  ui.warmup.classList.toggle('ready', waveform.ready && !saturatedChannels.length);
  ui.warmup.classList.toggle('warning', saturatedChannels.length > 0);
  waveformRenderer.setMetadata(waveform);
}

function renderPolledPlugins(plugins) {
  if (!state || !Array.isArray(plugins)) return;
  state = dashboardStateStore.update((current) => ({ ...current, plugins }));
  renderPlugins(plugins, state.session.state !== 'idle');
  void pluginVisualizations.reconcile(plugins);
}

function formatHertz(value) {
  return Number(value).toLocaleString('en-US', { maximumFractionDigits: 1 });
}

function renderWaveformFilter(filter = {}) {
  const lowHz = Number(filter.low_hz ?? 0.5);
  const highHz = Number(filter.high_hz ?? 40);
  if (document.activeElement !== ui.waveformFilterLow) {
    ui.waveformFilterLow.value = lowHz;
  }
  if (document.activeElement !== ui.waveformFilterHigh) {
    ui.waveformFilterHigh.value = highHz;
  }
  ui.waveformFilterStatus.textContent = `${formatHertz(lowHz)}–${formatHertz(highHz)} Hz · DISPLAY ONLY`;
  ui.waveformFilterStatus.classList.remove('warning');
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
  const bodyState = plugins.find((item) => item.id === 'mediapipe_body_state');
  const running = camera?.state === 'running';
  const metrics = ['CONNECTED'];
  if (cameraStatus?.fps) metrics.push(`VIEW ${cameraStatus.fps.toFixed(1)} FPS`);
  if (gesture?.state === 'running') {
    const inferenceFps = Number(mediapipeStatus?.inference_fps);
    metrics.push(Number.isFinite(inferenceFps) && inferenceFps > 0
      ? `MP ${inferenceFps.toFixed(1)} FPS`
      : 'MP WAIT');
    metrics.push(`${Number(mediapipeStatus?.hand_count) || 0} HANDS`);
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
    cameraOverlay.clearHands();
  }
  if (!running || bodyState?.state !== 'running') {
    cameraOverlay.clearBody();
  }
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

async function updateWaveformFilter(event) {
  event.preventDefault();
  const lowHz = Number(ui.waveformFilterLow.value);
  const highHz = Number(ui.waveformFilterHigh.value);
  if (!Number.isFinite(lowHz) || !Number.isFinite(highHz) || lowHz <= 0 || highHz <= lowHz || highHz >= 125) {
    ui.waveformFilterStatus.textContent = 'REQUIRE 0 < LOW < HIGH < 125 Hz';
    ui.waveformFilterStatus.classList.add('warning');
    return;
  }
  ui.waveformFilterApply.disabled = true;
  ui.waveformFilterStatus.textContent = 'APPLYING…';
  ui.waveformFilterStatus.classList.remove('warning');
  try {
    await api('/settings', {
      method: 'PATCH',
      body: JSON.stringify({
        waveform_filter: { low_hz: lowHz, high_hz: highHz },
      }),
    });
    render(await api('/state'));
  } catch (error) {
    ui.waveformFilterStatus.textContent = `FILTER ERROR · ${error.message}`;
    ui.waveformFilterStatus.classList.add('warning');
  } finally {
    ui.waveformFilterApply.disabled = false;
  }
}

ui.channelToggles.forEach((toggle) => {
  toggle.addEventListener('change', updateChannelSelection);
});

ui.waveformFilterForm.addEventListener('submit', updateWaveformFilter);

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
    cameraOverlay.onEvent(event);
    if (event.type === 'state.snapshot') render(event.payload);
    else if (event.type === 'waveform.status') {
      if (state) {
        state = dashboardStateStore.update((current) => ({
          ...current,
          waveform: { ...current.waveform, ...event.payload },
        }));
        renderWaveformMetadata(state.waveform, state.receiver);
        ui.record.disabled = !state.waveform.ready || !state.receiver.protocol_ready;
      }
    } else if (event.type === 'receiver.status') {
      if (state) {
        state = dashboardStateStore.update((current) => ({
          ...current,
          receiver: { ...current.receiver, ...event.payload },
        }));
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
    } else console.debug(event.type, event.payload);
  };
  socket.onclose = () => window.setTimeout(connectEvents, 1000);
}

function connectWaveform() {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
  const socket = new WebSocket(`${protocol}://${location.host}/api/v1/waveform`);
  const diagnostics = new OneShotDiagnostic((error) => console.error('WAVEFORM:', error));
  socket.binaryType = 'arraybuffer';
  socket.onmessage = ({ data }) => {
    try {
      if (typeof data === 'string') {
        const control = JSON.parse(data);
        if (!['hello', 'reset'].includes(control.type)) return;
        if (waveformStore) waveformStore.configure(control);
        else waveformStore = new WaveformStreamStore(control);
        waveformRenderer.setStore(waveformStore);
        waveformRenderer.setMetadata(state?.waveform || {});
        waveformRenderer.render(performance.now());
        return;
      }
      if (!waveformStore || !(data instanceof ArrayBuffer)) return;
      waveformStore.append(decodeWaveformFrame(data), performance.now());
    } catch (error) {
      diagnostics.report(error);
    }
  };
  socket.onclose = () => {
    waveformRenderer.reset();
    waveformRenderer.setStore(null);
    waveformStore = null;
    ui.accState.textContent = 'WAVEFORM DISCONNECTED';
    window.setTimeout(connectWaveform, 1000);
  };
}

const restoredState = dashboardStateStore.restore();
if (restoredState) render(restoredState);
render(await api('/state'));
waveformRenderer.start();
connectEvents();
connectWaveform();
window.setInterval(async () => {
  try {
    renderPolledPlugins(await api('/plugins'));
  } catch (error) {
    console.error('PLUGINS:', error);
  }
}, 500);
