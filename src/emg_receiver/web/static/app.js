import { PluginVisualizationHost } from '/static/plugin_visualizations.js';
import { DevelopmentReloader } from '/static/development_reload.js';
import { DashboardStateStore } from '/static/dashboard_state.js';
import { ModePreferences } from '/static/mode_preferences.js';
import { createCameraOverlay } from '/static/camera_overlay.js';
import { createReviewCameraView } from '/static/review_camera_view.js';
import { createHipAngleChart } from '/static/hip_angle_chart.js';
import { createBaselineChart } from '/static/baseline_chart.js';
import { PreprocessingPage } from '/static/preprocessing_page.js';
import {
  OneShotDiagnostic,
  WaveformStreamStore,
  decodeWaveformFrame,
} from '/static/waveform_stream.js';
import { WaveformRenderer } from '/static/waveform_renderer.js';
import {
  ReviewController,
  createReviewWaveformStore,
  modelModuleDetail,
} from '/static/review_controller.js';
import {
  categoricalTimelineGeometry,
  modelTimelineGeometry,
  nearestFrameIndex,
  riseLabelGeometry,
  timelineX,
} from '/static/review_timeline.js';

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
  cameraLabelMode: document.querySelector('#camera-label-mode'),
  cameraLabelDescription: document.querySelector('#camera-label-description'),
  cameraLabelState: document.querySelector('#camera-label-state'),
  reviewLabelDescription: document.querySelector('#review-label-description'),
  cameraPlaceholder: document.querySelector('#camera-placeholder'),
  reconnect: document.querySelector('#reconnect-button'),
  record: document.querySelector('#record-button'),
  waveformCanvases: [...document.querySelectorAll('[data-waveform-channel]')],
  channelToggles: [...document.querySelectorAll('[data-channel-index]')],
  liveTab: document.querySelector('#live-tab'),
  reviewTab: document.querySelector('#review-tab'),
  preprocessingTab: document.querySelector('#preprocessing-tab'),
  preprocessingPage: document.querySelector('#preprocessing-page'),
  dashboardContent: document.querySelector('#dashboard-content'),
  reviewControls: document.querySelector('#review-controls'),
  reviewSession: document.querySelector('#review-session'),
  reviewPlay: document.querySelector('#review-play'),
  reviewBack: document.querySelector('#review-back'),
  reviewForward: document.querySelector('#review-forward'),
  reviewProgress: document.querySelector('#review-progress'),
  reviewTime: document.querySelector('#review-time'),
  reviewVideo: document.querySelector('#review-video'),
  cameraLabelToggle: document.querySelector('#camera-label-toggle'),
  hipAngleToggle: document.querySelector('#hip-angle-toggle'),
  baselineToggle: document.querySelector('#review-baseline-toggle'),
  reviewCameraToggle: document.querySelector('#review-camera-toggle'),
  reviewModels: document.querySelector('#review-models'),
  reviewTimelines: document.querySelector('#review-timelines'),
};

const pluginVisualizations = new PluginVisualizationHost({
  container: ui.pluginVisualizations,
});
const waveformRenderer = new WaveformRenderer({
  waveformCanvases: ui.waveformCanvases,
});
const developmentReloader = new DevelopmentReloader(() => window.location.reload());
const dashboardStateStore = new DashboardStateStore(window.history);
const modePreferences = new ModePreferences(window.localStorage);
const savedReview = modePreferences.get('review');
const cameraOverlay = createCameraOverlay({ canvas: ui.cameraOverlay });
const reviewCameraView = createReviewCameraView({
  body: document.body, button: ui.reviewCameraToggle, visible: savedReview.camera_visible ?? false,
});

let state = null;
let waveformStore = null;
let cameraStreaming = false;
let cameraStatus = null;
let mediapipeStatus = null;
let bodyStateStatus = null;
let dashboardMode = 'live';
let cameraLabelEnabled = savedReview.camera_label ?? true;
let hipAngleEnabled = savedReview.hip_angle ?? true;
let reviewFilter = savedReview.waveform_filter ?? null;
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
  renderWaveformFilter(dashboardMode === 'review' ? reviewFilter : next.settings?.waveform_filter);
  renderCameraLabeling(next);
  renderPlugins(next.plugins, next.session.state !== 'idle');
  void pluginVisualizations.reconcile(next.plugins);
}

function usesHostTiming(receiver) {
  return receiver.timing_source === 'host_sample_counter';
}

function selectedCameraLabelMode() {
  return state?.camera_label_modes?.find((mode) => mode.id === ui.cameraLabelMode.value);
}

function renderCameraLabelState() {
  const mode = selectedCameraLabelMode();
  if (!bodyStateStatus || !mode) {
    ui.cameraLabelState.textContent = '—';
    return;
  }
  const angle = bodyStateStatus[mode.angle_field];
  ui.cameraLabelState.textContent = [
    bodyStateStatus.state.replaceAll('_', ' '),
    ...(Number.isFinite(angle) ? [`${mode.angle_label} ${angle.toFixed(1)}°`] : []),
  ].join(' · ');
}

function renderCameraLabeling(next) {
  const modes = next.camera_label_modes || [];
  ui.cameraLabelMode.replaceChildren(...modes.map((mode) => {
    const option = document.createElement('option');
    option.value = mode.id;
    option.textContent = mode.label;
    return option;
  }));
  ui.cameraLabelMode.value = next.settings?.plugin_settings?.mediapipe_body_state?.label_mode ?? modes[0]?.id;
  ui.cameraLabelMode.disabled = next.session.state !== 'idle';
  ui.cameraLabelDescription.textContent = selectedCameraLabelMode()?.description ?? '';
  renderCameraLabelState();
}

function renderWaveformMetadata(waveform, receiver) {
  if (dashboardMode !== 'live') return;
  ui.samples.textContent = `${waveform.received_samples} SAMPLES`;
  const saturatedChannels = waveform.saturated_channels || [];
  if (saturatedChannels.length) {
    ui.warmup.textContent = `SIGNAL SATURATED · ${saturatedChannels.join(', ')} · CHECK ELECTRODES / ADC`;
  } else if (waveform.ready) {
    ui.warmup.textContent = usesHostTiming(receiver)
      ? 'WAVEFORM READY · HOST TIMING' : 'WAVEFORM / TIME CALIBRATED';
  } else if (receiver.state === 'connected' && !receiver.protocol_ready) {
    ui.warmup.textContent = 'BLE CONNECTED · WAITING FOR EXG DATA';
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
  ui.sync.textContent = receiver.clock_ready ? 'LOCKED' : (usesHostTiming(receiver) ? 'HOST' : 'WAIT');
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
    control.textContent = {
      loading: 'LOADING…',
      stopping: 'STOPPING…',
      running: 'DISABLE',
    }[plugin.state] || 'ENABLE';
    control.disabled = locked || ['loading', 'stopping'].includes(plugin.state);
    control.addEventListener('click', async () => {
      const enabled = plugin.state !== 'running';
      control.disabled = true;
      control.textContent = enabled ? 'LOADING…' : 'STOPPING…';
      try {
        await setPlugin(plugin.id, enabled);
      } finally {
        if (control.isConnected) {
          control.disabled = false;
          control.textContent = plugin.state === 'running' ? 'DISABLE' : 'ENABLE';
        }
      }
    });
    const status = document.createElement('span');
    status.className = `plugin-state ${plugin.state}`;
    status.textContent = plugin.state;
    row.append(text, control, status);
    return row;
  }));
  renderCamera(plugins);
}

function renderCamera(plugins) {
  if (dashboardMode === 'preprocessing') return;
  if (dashboardMode === 'review') {
    ui.cameraState.textContent = 'RECORDED · TIMESTAMP ALIGNED';
    return;
  }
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
    bodyStateStatus = null;
    renderCameraLabelState();
  }
}

function formatDuration(seconds) {
  const value = Math.max(0, Number(seconds) || 0);
  const minutes = Math.floor(value / 60);
  const remainder = Math.floor(value % 60);
  return `${String(minutes).padStart(2, '0')}:${String(remainder).padStart(2, '0')}`;
}

function createTimeline(title) {
  const article = document.createElement('article');
  article.className = 'plugin-visualization';
  const heading = document.createElement('h3');
  heading.className = 'plugin-chart-title';
  heading.textContent = title;
  const canvas = document.createElement('canvas');
  canvas.className = 'plugin-chart-canvas';
  article.append(heading, canvas);
  return { article, canvas };
}

function canvasFrame(canvas) {
  const ratio = window.devicePixelRatio || 1;
  const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
  const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
  if (canvas.width !== width || canvas.height !== height) {
    canvas.width = width;
    canvas.height = height;
  }
  const context = canvas.getContext('2d');
  context.clearRect(0, 0, width, height);
  context.fillStyle = '#151a20';
  context.fillRect(0, 0, width, height);
  return { context, width, height };
}

function drawBodyStateTimeline(canvas, session, playheadNs) {
  const { context, width, height } = canvasFrame(canvas);
  const start = playheadNs - 2_500_000_000;
  const end = playheadNs + 2_500_000_000;
  const rows = session?.body_timeline || [];
  rows.forEach((row, index) => {
    const nextTimestamp = Number(rows[index + 1]?.timestamp_ns ?? row.timestamp_ns);
    const left = Math.max(start, Number(row.timestamp_ns));
    const right = Math.min(end, nextTimestamp);
    if (right < start || left > end) return;
    context.fillStyle = row.state === 'STANDING'
      ? '#52d4a2' : (['SITTING', 'BEND_KNEE'].includes(row.state) ? '#ffc857' : '#6b7280');
    context.fillRect(
      timelineX(left, { startNs: start, endNs: end, width }), 0,
      Math.max(1, (right - left) / (end - start) * width), height,
    );
  });
  context.strokeStyle = '#ff5c5c';
  context.lineWidth = 2;
  (session?.rise_timestamps_ns || []).forEach((timestamp) => {
    if (timestamp < start || timestamp > end) return;
    const x = timelineX(timestamp, { startNs: start, endNs: end, width });
    context.beginPath(); context.moveTo(x, 0); context.lineTo(x, height); context.stroke();
  });
}

function drawRiseLabelTimeline(canvas, riseTimestampsNs, playheadNs) {
  const { context, width, height } = canvasFrame(canvas);
  const geometry = riseLabelGeometry(riseTimestampsNs, {
    startNs: playheadNs - 2_500_000_000,
    endNs: playheadNs + 2_500_000_000,
    width,
  });
  context.fillStyle = '#8f4545';
  geometry.bands.forEach((band) => context.fillRect(band.x, 0, band.width, height));
  context.strokeStyle = '#ff5c5c';
  context.lineWidth = 2;
  geometry.markers.forEach((x) => {
    context.beginPath(); context.moveTo(x, 0); context.lineTo(x, height); context.stroke();
  });
}

function drawModelTimeline(canvas, series, playheadNs) {
  const { context, width, height } = canvasFrame(canvas);
  if (!series) return;
  const geometry = modelTimelineGeometry(series, {
    startNs: playheadNs - 2_500_000_000,
    endNs: playheadNs + 2_500_000_000,
    width,
    height,
  });
  context.strokeStyle = '#ffc857';
  context.setLineDash([5, 4]);
  context.beginPath(); context.moveTo(0, geometry.thresholdY); context.lineTo(width, geometry.thresholdY); context.stroke();
  context.setLineDash([]);
  context.strokeStyle = '#52d4a2';
  context.beginPath();
  geometry.probabilities.forEach((point, index) => {
    if (index) context.lineTo(point.x, point.y); else context.moveTo(point.x, point.y);
  });
  context.stroke();
  context.strokeStyle = '#ff5c5c';
  geometry.triggers.forEach((x) => {
    context.beginPath(); context.moveTo(x, 0); context.lineTo(x, height); context.stroke();
  });
}

function drawRecordedPluginTimeline(canvas, rows, playheadNs) {
  const { context, width, height } = canvasFrame(canvas);
  const labelKey = rows.some((row) => row.gesture != null) ? 'gesture' : 'state';
  const runs = categoricalTimelineGeometry(rows, {
    startNs: playheadNs - 2_500_000_000,
    endNs: playheadNs + 2_500_000_000,
    width,
  }, labelKey);
  runs.forEach((run) => {
    context.fillStyle = {
      SITTING: '#4D6BFF',
      STANDING: '#FF6B4A',
      UNKNOWN: '#6b7280',
      OTHER: '#6b7280',
      FIST: '#ff9f43',
    }[run.label] ?? '#4d96ff';
    context.fillRect(run.x, 0, run.width, height);
  });
}

let reviewTimelineDraws = [];
let reviewPoseIndex = null;
let reviewHipAngleChart = null;
let reviewBaselineChart = null;

function currentTimelinePlayhead() {
  return dashboardMode === 'live'
    ? Date.now() * 1_000_000
    : Number(reviewController.playheadNs || 0);
}

function drawReviewTimelines(playhead = currentTimelinePlayhead()) {
  reviewTimelineDraws.forEach((draw) => draw(playhead));
}

function rebuildReviewTimelines() {
  reviewHipAngleChart?.destroy();
  reviewHipAngleChart = null;
  reviewBaselineChart?.destroy();
  reviewBaselineChart = null;
  const session = reviewController.session;
  const items = [];
  const draws = [];
  if (dashboardMode === 'review' && session) {
    if (hipAngleEnabled) {
      const article = document.createElement('article');
      article.className = 'plugin-visualization';
      const chart = createHipAngleChart({ root: article, animate: false });
      chart.setSamples(session.body_timeline || []);
      reviewHipAngleChart = chart;
      items.push(article);
      draws.push((playhead) => chart.setReviewPlayhead(playhead));
    }
    if (cameraLabelEnabled) {
      const body = createTimeline(`CAMERA LABEL · ${session.state_label ?? '135° BODY STATE'}`);
      items.push(body.article);
      draws.push((playhead) => drawBodyStateTimeline(body.canvas, session, playhead));
      const rise = createTimeline('CAMERA LABEL · RISING [t−100 ms, t)');
      items.push(rise.article);
      draws.push((playhead) => drawRiseLabelTimeline(
        rise.canvas, session.rise_timestamps_ns || [], playhead,
      ));
    }
    Object.entries(session.plugin_timelines || {}).forEach(([pluginId, rows]) => {
      if (pluginId === 'baseline') return;
      const timeline = createTimeline(pluginId.replaceAll('_', ' ').toUpperCase());
      items.push(timeline.article);
      draws.push((playhead) => drawRecordedPluginTimeline(timeline.canvas, rows, playhead));
    });
    if (reviewController.baselineEnabled) {
      const article = document.createElement('article');
      article.className = 'plugin-visualization';
      const chart = createBaselineChart({ root: article, animate: false });
      chart.setSamples(reviewController.baselineSamples());
      chart.markRecordingStart(session.started_epoch_ns);
      reviewBaselineChart = chart;
      items.push(article);
      draws.push((playhead) => chart.setReviewPlayhead(playhead));
    }
  }
  reviewController.models.forEach((model) => {
    if (!reviewController.enabledModels.has(model.model_id)) return;
    const timeline = createTimeline(`${model.filename} · ${model.architecture.toUpperCase()}`);
    items.push(timeline.article);
    draws.push((playhead) => {
      let series = reviewController.replayFor(model.model_id);
      if (dashboardMode === 'live') {
        const events = reviewController.liveSeries.get(model.model_id) || [];
        series = {
          timestamps_ns: events.map((item) => item.timestamp_ns),
          rising_probabilities: events.map((item) => item.rising_probability),
          trigger_marker_timestamps_ns: events.filter((item) => item.triggered)
            .map((item) => item.trigger_timestamp_ns),
          threshold: model.threshold,
        };
      }
      drawModelTimeline(timeline.canvas, series, playhead);
    });
  });
  reviewTimelineDraws = draws;
  ui.reviewTimelines.replaceChildren(...items);
  drawReviewTimelines();
}

function renderReviewModels(models) {
  ui.reviewModels.replaceChildren(...models.map((model) => {
    const row = document.createElement('div');
    row.className = 'plugin';
    const text = document.createElement('div');
    const name = document.createElement('strong');
    name.textContent = model.filename;
    const detail = document.createElement('small');
    detail.textContent = modelModuleDetail(model);
    text.append(name, document.createElement('br'), detail);
    const button = document.createElement('button');
    const enabled = reviewController.enabledModels.has(model.model_id);
    const pending = reviewController.pendingModels.get(model.model_id);
    button.textContent = pending
      ? (pending.enabled ? 'LOADING…' : 'STOPPING…')
      : (enabled ? 'DISABLE' : 'ENABLE');
    button.disabled = Boolean(pending);
    button.addEventListener('click', async () => {
      try {
        await reviewController.setModelEnabled(model.model_id, !enabled);
      } catch (error) {
        console.error(`MODEL ${model.model_id}:`, error);
      }
    });
    row.append(text, button);
    return row;
  }));
  rebuildReviewTimelines();
}

function renderReviewSessionLoading(sessionKey) {
  if (dashboardMode !== 'review') return;
  ui.reviewSession.value = sessionKey ?? '';
  ui.reviewPlay.disabled = true;
  ui.reviewPlay.textContent = sessionKey ? 'LOADING VIDEO…' : 'NO SESSION';
  ui.reviewProgress.value = '0';
  ui.reviewProgress.max = '0';
  ui.reviewTime.textContent = '00:00 / 00:00';
  ui.reviewLabelDescription.textContent = '';
  ui.samples.textContent = sessionKey ? 'LOADING SESSION…' : '0 RECORDED SAMPLES';
  ui.warmup.textContent = sessionKey ? 'LOADING RECORDED DATA…' : 'SELECT A SESSION';
  ui.cameraState.textContent = sessionKey ? 'LOADING RECORDING…' : 'NO RECORDING';
  ui.cameraPlaceholder.hidden = false;
  cameraOverlay.setRecordedPose([]);
  waveformRenderer.setStore(null);
  waveformRenderer.reset();
  reviewTimelineDraws = [];
  reviewHipAngleChart?.destroy();
  reviewHipAngleChart = null;
  reviewBaselineChart?.destroy();
  reviewBaselineChart = null;
  ui.reviewTimelines.replaceChildren();
}

function renderReviewSession(session) {
  if (dashboardMode !== 'review') return;
  ui.reviewPlay.disabled = ui.reviewVideo.readyState < 1;
  ui.reviewPlay.textContent = ui.reviewPlay.disabled
    ? 'LOADING VIDEO…' : (ui.reviewVideo.paused ? 'PLAY' : 'PAUSE');
  ui.reviewSession.value = session.session_key;
  ui.cameraPlaceholder.hidden = true;
  ui.cameraState.textContent = 'RECORDED · TIMESTAMP ALIGNED';
  ui.reviewLabelDescription.textContent = session.label_description ?? '';
  const frames = session.camera_frames || [];
  const duration = frames.length > 1
    ? (Number(frames.at(-1).timestamp_ns) - Number(frames[0].timestamp_ns)) / 1_000_000_000
    : 0;
  ui.reviewProgress.max = String(duration);
  ui.reviewProgress.value = '0';
  ui.samples.textContent = `${session.exg.length} RECORDED SAMPLES`;
  ui.warmup.textContent = `${session.display_filter.low_hz}–${session.display_filter.high_hz} Hz · DISPLAY ONLY`;
  if (dashboardMode === 'review') waveformRenderer.setStore(createReviewWaveformStore(session));
  reviewPoseIndex = null;
  rebuildReviewTimelines();
  saveReviewPreferences();
}

function renderReviewSessions(sessions) {
  const selected = reviewController.sessionKey;
  ui.reviewSession.replaceChildren(...sessions.map((item) => {
    const option = document.createElement('option');
    option.value = item.session_key;
    option.textContent = `${item.display_name ?? item.session_key} · ${item.state.toUpperCase()}`;
    return option;
  }));
  if (selected && sessions.some((item) => item.session_key === selected)) {
    ui.reviewSession.value = selected;
  }
}

function renderReviewPlayhead(playheadNs, session) {
  if (dashboardMode !== 'review' || !session) return;
  waveformRenderer.setReviewPlayhead(playheadNs / 1_000_000);
  waveformRenderer.render();
  const frames = session.camera_frames || [];
  const start = Number(frames[0]?.timestamp_ns ?? playheadNs);
  const end = Number(frames.at(-1)?.timestamp_ns ?? playheadNs);
  const elapsed = Math.max(0, (playheadNs - start) / 1_000_000_000);
  const duration = Math.max(0, (end - start) / 1_000_000_000);
  const progress = String(elapsed);
  if (ui.reviewProgress.value !== progress) ui.reviewProgress.value = progress;
  const timeLabel = `${formatDuration(elapsed)} / ${formatDuration(duration)}`;
  if (ui.reviewTime.textContent !== timeLabel) ui.reviewTime.textContent = timeLabel;
  const poseIndex = nearestFrameIndex(session.body_timeline || [], playheadNs);
  if (poseIndex !== reviewPoseIndex) {
    cameraOverlay.setRecordedPose(poseIndex >= 0
      ? session.body_timeline[poseIndex].pose_landmarks
      : []);
    reviewPoseIndex = poseIndex;
  }
  drawReviewTimelines(playheadNs);
}

function switchDashboardMode(mode) {
  if (dashboardMode === 'review' && mode !== 'review') saveReviewPreferences();
  if (dashboardMode === 'preprocessing' && mode !== 'preprocessing') preprocessingPage.deactivate();
  if (mode === 'review') reviewFilter ??= { ...state.settings.waveform_filter };
  dashboardMode = mode;
  renderWaveformFilter(mode === 'review' ? reviewFilter : state.settings.waveform_filter);
  ui.cameraLabelToggle.textContent = cameraLabelEnabled ? 'DISABLE' : 'ENABLE';
  ui.hipAngleToggle.textContent = hipAngleEnabled ? 'DISABLE' : 'ENABLE';
  ui.hipAngleToggle.setAttribute('aria-pressed', String(hipAngleEnabled));
  cameraOverlay.setMode(mode);
  document.body.classList.toggle('review-mode', mode === 'review');
  document.body.classList.toggle('preprocessing-mode', mode === 'preprocessing');
  ui.dashboardContent.hidden = mode === 'preprocessing';
  ui.preprocessingPage.hidden = mode !== 'preprocessing';
  ui.reviewControls.hidden = mode !== 'review';
  ui.liveTab.setAttribute('aria-selected', String(mode === 'live'));
  ui.reviewTab.setAttribute('aria-selected', String(mode === 'review'));
  ui.preprocessingTab.setAttribute('aria-selected', String(mode === 'preprocessing'));
  ui.liveTab.tabIndex = mode === 'live' ? 0 : -1;
  ui.reviewTab.tabIndex = mode === 'review' ? 0 : -1;
  ui.preprocessingTab.tabIndex = mode === 'preprocessing' ? 0 : -1;
  ui.reviewVideo.hidden = mode !== 'review';
  ui.camera.hidden = mode !== 'live' || !cameraStreaming;
  if (mode !== 'live' && cameraStreaming) {
    ui.camera.removeAttribute('src');
    cameraStreaming = false;
  }
  if (mode === 'preprocessing') {
    waveformRenderer.stop();
    waveformRenderer.setStore(null);
  } else if (mode === 'review') {
    waveformRenderer.stop();
    ui.cameraPlaceholder.hidden = Boolean(reviewController.session);
    if (reviewController.session) renderReviewSession(reviewController.session);
    else renderReviewSessionLoading(reviewController.sessionKey);
    if (reviewController.playheadNs) renderReviewPlayhead(reviewController.playheadNs, reviewController.session);
  } else {
    reviewPoseIndex = null;
    waveformRenderer.setLiveMode();
    waveformRenderer.setStore(waveformStore);
    if (state) {
      renderWaveformMetadata(state.waveform, state.receiver);
      renderCamera(state.plugins);
    }
    waveformRenderer.render();
    waveformRenderer.start();
  }
  rebuildReviewTimelines();
}

const reviewController = new ReviewController({
  api,
  video: ui.reviewVideo,
  getDisplayFilter: () => reviewFilter,
  initialSelection: savedReview.selection,
  onModeChange: switchDashboardMode,
  onSession: renderReviewSession,
  onSessionLoading: renderReviewSessionLoading,
  onSessions: renderReviewSessions,
  onModels: renderReviewModels,
  onBaseline: () => {
    ui.baselineToggle.textContent = reviewController.baselineEnabled ? 'DISABLE' : 'ENABLE';
    ui.baselineToggle.setAttribute('aria-pressed', String(reviewController.baselineEnabled));
    rebuildReviewTimelines();
  },
  onPlayhead: renderReviewPlayhead,
});
const preprocessingPage = new PreprocessingPage({
  root: ui.preprocessingPage,
  api,
  getDisplayFilter: () => state?.settings?.waveform_filter,
  preferences: modePreferences,
  onReview: (sessionKey, timestampNs) => activateTab('review', { sessionKey, timestampNs }),
  onSessionRenamed: (oldKey, renamed) => {
    reviewController.renameSession(oldKey, renamed);
    const selection = modePreferences.get('review').selection;
    if (selection?.session_key === oldKey) {
      modePreferences.save('review', { selection: { ...selection, session_key: renamed.session_key } });
    }
    saveReviewPreferences();
  },
  onSessionDeleted: (sessionKey) => {
    reviewController.forgetSession(sessionKey);
    if (modePreferences.get('review').selection?.session_key === sessionKey) {
      modePreferences.save('review', { selection: null });
    }
    saveReviewPreferences();
  },
});

function saveReviewPreferences() {
  modePreferences.save('review', {
    waveform_filter: reviewFilter,
    camera_label: cameraLabelEnabled, hip_angle: hipAngleEnabled,
    camera_visible: reviewCameraView.visible,
    selection: reviewController.sessionKey ? {
      session_key: reviewController.sessionKey, playhead_ns: reviewController.playheadNs,
    } : modePreferences.get('review').selection,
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
    if (dashboardMode === 'review') {
      reviewFilter = { low_hz: lowHz, high_hz: highHz };
      saveReviewPreferences();
      await reviewController.refreshWaveform();
      renderWaveformFilter(reviewFilter);
    } else {
      await api('/settings', {
        method: 'PATCH',
        body: JSON.stringify({
          waveform_filter: { low_hz: lowHz, high_hz: highHz },
        }),
      });
      render(await api('/state'));
    }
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

ui.cameraLabelMode.addEventListener('change', async () => {
  const labelMode = ui.cameraLabelMode.value;
  ui.cameraLabelMode.disabled = true;
  bodyStateStatus = null;
  try {
    const settings = state.settings.plugin_settings;
    await api('/settings', {
      method: 'PATCH', body: JSON.stringify({ plugin_settings: {
        ...settings, mediapipe_body_state: { ...settings.mediapipe_body_state, label_mode: labelMode },
      } }),
    });
    render(await api('/state'));
  } catch (error) {
    renderCameraLabeling(state);
    ui.cameraLabelDescription.textContent = error.message;
  }
});

async function activateTab(mode, options) {
  try {
    const activation = reviewController.activate(mode, options);
    const tabs = { live: ui.liveTab, review: ui.reviewTab, preprocessing: ui.preprocessingTab };
    tabs[mode].focus();
    await activation;
    if (mode === 'preprocessing' && dashboardMode === mode) await preprocessingPage.activate();
  } catch (error) {
    console.error('SESSION REVIEW:', error);
  }
}

ui.liveTab.addEventListener('click', () => activateTab('live'));
ui.reviewTab.addEventListener('click', () => activateTab('review'));
ui.preprocessingTab.addEventListener('click', () => activateTab('preprocessing'));
const dashboardTabs = [ui.liveTab, ui.reviewTab, ui.preprocessingTab];
const dashboardModes = ['live', 'review', 'preprocessing'];
dashboardTabs.forEach((tab, index) => {
  tab.addEventListener('keydown', (event) => {
    if (event.key === 'ArrowRight') {
      event.preventDefault();
      void activateTab(dashboardModes[(index + 1) % dashboardTabs.length]);
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      void activateTab(dashboardModes[(index + dashboardTabs.length - 1) % dashboardTabs.length]);
    }
  });
});
ui.reviewSession.addEventListener('change', () => reviewController.selectSession(ui.reviewSession.value));
ui.cameraLabelToggle.addEventListener('click', () => {
  cameraLabelEnabled = !cameraLabelEnabled;
  ui.cameraLabelToggle.textContent = cameraLabelEnabled ? 'DISABLE' : 'ENABLE';
  rebuildReviewTimelines();
  saveReviewPreferences();
});
ui.hipAngleToggle.addEventListener('click', () => {
  hipAngleEnabled = !hipAngleEnabled;
  ui.hipAngleToggle.textContent = hipAngleEnabled ? 'DISABLE' : 'ENABLE';
  ui.hipAngleToggle.setAttribute('aria-pressed', String(hipAngleEnabled));
  rebuildReviewTimelines();
  saveReviewPreferences();
});
ui.baselineToggle.addEventListener('click', async () => {
  ui.baselineToggle.disabled = true;
  try {
    await reviewController.setBaselineEnabled(!reviewController.baselineEnabled);
  } catch (error) {
    console.error('REVIEW BASELINE:', error);
  } finally {
    ui.baselineToggle.disabled = false;
  }
});
ui.reviewCameraToggle.addEventListener('click', () => {
  reviewCameraView.toggle();
  saveReviewPreferences();
});
ui.reviewBack.addEventListener('click', () => reviewController.skip(-5));
ui.reviewForward.addEventListener('click', () => reviewController.skip(5));
ui.reviewPlay.addEventListener('click', () => reviewController.togglePlayback());
ui.reviewProgress.addEventListener('input', () => {
  const first = Number(reviewController.session?.camera_frames?.[0]?.timestamp_ns || 0);
  void reviewController.seek(first + Number(ui.reviewProgress.value) * 1_000_000_000);
});
ui.reviewVideo.addEventListener('loadedmetadata', () => {
  reviewController.videoMetadataReady();
  if (reviewController.session) {
    ui.reviewPlay.disabled = false;
    ui.reviewPlay.textContent = ui.reviewVideo.paused ? 'PLAY' : 'PAUSE';
  }
});
ui.reviewVideo.addEventListener('error', () => {
  ui.reviewPlay.disabled = true;
  ui.reviewPlay.textContent = 'VIDEO ERROR';
  ui.cameraState.textContent = 'RECORDED VIDEO ERROR';
});
ui.reviewVideo.addEventListener('play', () => {
  ui.reviewPlay.textContent = 'PAUSE';
  reviewController.startPlaybackSync();
});
ui.reviewVideo.addEventListener('pause', () => {
  ui.reviewPlay.textContent = reviewController.session ? 'PLAY' : 'LOADING VIDEO…';
  reviewController.stopPlaybackSync();
  saveReviewPreferences();
});
ui.reviewVideo.addEventListener('seeked', () => saveReviewPreferences());
ui.reviewVideo.addEventListener('ended', () => {
  reviewController.syncFromVideo();
  reviewController.stopPlaybackSync();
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
    cameraOverlay.onEvent(event);
    if (event.type === 'plugin.result.mediapipe_body_state') {
      bodyStateStatus = event.payload;
      renderCameraLabelState();
    }
    if (event.type.startsWith('plugin.result.sit_to_stand.')) {
      const modelId = event.type.slice('plugin.result.sit_to_stand.'.length);
      reviewController.onLiveModelEvent(modelId, event.payload);
      if (dashboardMode === 'live') drawReviewTimelines();
    }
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
          if (dashboardMode !== 'live') return;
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
        if (dashboardMode === 'live') waveformRenderer.setStore(waveformStore);
        waveformRenderer.setMetadata(state?.waveform || {});
        waveformRenderer.render();
        return;
      }
      if (!waveformStore || !(data instanceof ArrayBuffer)) return;
      waveformStore.append(decodeWaveformFrame(data), performance.now());
    } catch (error) {
      diagnostics.report(error);
    }
  };
  socket.onclose = () => {
    if (dashboardMode === 'live') {
      waveformRenderer.reset();
      waveformRenderer.setStore(null);
    }
    waveformStore = null;
    window.setTimeout(connectWaveform, 1000);
  };
}

const restoredState = dashboardStateStore.restore();
window.addEventListener('pagehide', () => {
  saveReviewPreferences();
  preprocessingPage.savePreferences();
});
if (restoredState) render(restoredState);
render(await api('/state'));
waveformRenderer.start();
window.addEventListener('resize', () => waveformRenderer.render());
connectEvents();
connectWaveform();
window.setInterval(async () => {
  try {
    renderPolledPlugins(await api('/plugins'));
  } catch (error) {
    console.error('PLUGINS:', error);
  }
}, 500);
await reviewController.loadModels();
