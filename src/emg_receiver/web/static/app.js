const ui = {
  ble: document.querySelector('#ble-state'),
  sync: document.querySelector('#sync-state'),
  session: document.querySelector('#session-state'),
  samples: document.querySelector('#sample-count'),
  warmup: document.querySelector('#warmup'),
  plugins: document.querySelector('#plugins'),
  cameraPanel: document.querySelector('#camera-panel'),
  camera: document.querySelector('#camera-preview'),
  connect: document.querySelector('#connect-button'),
  record: document.querySelector('#record-button'),
  events: document.querySelector('#events'),
  canvas: document.querySelector('#waveform'),
};

let state = null;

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
  ui.ble.textContent = next.receiver.state.toUpperCase();
  ui.sync.textContent = next.receiver.clock_ready ? 'LOCKED' : 'WAIT';
  ui.session.textContent = next.session.state.toUpperCase();
  ui.samples.textContent = `${next.waveform.received_samples} SAMPLES`;
  ui.warmup.textContent = next.waveform.ready ? 'WAVEFORM / TIME CALIBRATED' : 'COLLECTING 10 SECOND WARM-UP';
  ui.warmup.classList.toggle('ready', next.waveform.ready);
  ui.record.textContent = next.session.state === 'recording' ? 'STOP' : 'START';
  ui.record.disabled = !next.waveform.ready || !next.receiver.clock_ready;
  renderPlugins(next.plugins, next.session.state !== 'idle');
  drawWaveform(next.waveform);
}

function renderPlugins(plugins, locked) {
  ui.plugins.replaceChildren(...plugins.map((plugin) => {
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
  const cameraRunning = plugins.some((item) => item.id === 'camera' && item.state === 'running');
  ui.cameraPanel.hidden = !cameraRunning;
  ui.camera.src = cameraRunning ? `/api/v1/camera/stream.mjpeg?t=${Date.now()}` : '';
}

function drawWaveform(waveform) {
  const canvas = ui.canvas;
  const ratio = window.devicePixelRatio || 1;
  const width = Math.floor(canvas.clientWidth * ratio);
  const height = Math.floor(canvas.clientHeight * ratio);
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const context = canvas.getContext('2d');
  context.clearRect(0, 0, width, height);
  context.strokeStyle = '#222a32';
  context.lineWidth = 1;
  for (let x = 0; x <= width; x += width / 10) {
    context.beginPath();
    context.moveTo(x, 0);
    context.lineTo(x, height);
    context.stroke();
  }
  const values = waveform.channels.CH1 || [];
  if (values.length < 2) return;
  context.strokeStyle = '#52d4a2';
  context.lineWidth = ratio;
  context.beginPath();
  values.forEach((value, index) => {
    const x = index * width / (values.length - 1);
    const y = height / 2 - value / 0.00045 * height / 2;
    if (index === 0) context.moveTo(x, y); else context.lineTo(x, y);
  });
  context.stroke();
}

async function setPlugin(id, enabled) {
  try {
    await api(`/plugins/${id}/state`, { method: 'PUT', body: JSON.stringify({ enabled }) });
    render(await api('/state'));
  } catch (error) {
    addEvent(`PLUGIN ${id}: ${error.message}`);
  }
}

ui.connect.addEventListener('click', async () => {
  try {
    await api('/ble/connect', { method: 'POST', body: '{}' });
    render(await api('/state'));
  } catch (error) {
    addEvent(`BLE: ${error.message}`);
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
    addEvent(`SESSION: ${error.message}`);
  }
});

function addEvent(message) {
  const item = document.createElement('li');
  item.textContent = `${new Date().toLocaleTimeString()}  ${message}`;
  ui.events.prepend(item);
  while (ui.events.children.length > 30) ui.events.lastElementChild.remove();
}

function connectEvents() {
  const protocol = location.protocol === 'https:' ? 'wss' : 'ws';
  const socket = new WebSocket(`${protocol}://${location.host}/api/v1/events`);
  socket.onmessage = ({ data }) => {
    const event = JSON.parse(data);
    if (event.type === 'state.snapshot') render(event.payload);
    else if (event.type === 'waveform.snapshot') drawWaveform(event.payload);
    else addEvent(`${event.type}: ${JSON.stringify(event.payload)}`);
  };
  socket.onclose = () => window.setTimeout(connectEvents, 1000);
}

render(await api('/state'));
connectEvents();
window.setInterval(async () => render(await api('/state')), 500);
