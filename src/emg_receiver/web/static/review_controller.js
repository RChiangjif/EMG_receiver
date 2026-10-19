import { TypedRing } from './waveform_stream.js?v=20261006-5';
import {
  correctedPlaybackRate,
  mediaTimeForTimestamp,
  timestampForMediaTime,
} from './review_timeline.js?v=20261019-2';

const reviewWaveformStores = new WeakMap();

export function modelModuleDetail(model) {
  return `${model.architecture.toUpperCase()} · ${model.window_seconds.toFixed(1)} S · THRESHOLD ${model.threshold.toFixed(2)} · OOF LOG LOSS ${model.oof_log_loss.toFixed(4)} · OOF EVENT F1 ${model.oof_event_f1.toFixed(3)}`;
}

export function createReviewWaveformStore(session) {
  const cached = reviewWaveformStores.get(session);
  if (cached) return cached;
  const rows = Array.isArray(session?.exg) ? session.exg : [];
  const capacity = Math.max(1, rows.length);
  const exgRings = new Map();
  for (let channel = 0; channel < 4; channel += 1) {
    const ring = new TypedRing(capacity, Float32Array, Number.NaN);
    ring.append(Float32Array.from(rows, (row) => Number(
      row[`display_CH${channel + 1}`] ?? row[`CH${channel + 1}`],
    )));
    exgRings.set(channel, ring);
  }
  const timestamps = new TypedRing(capacity, BigInt64Array, 0n);
  timestamps.append(BigInt64Array.from(rows, (row) => BigInt(row.timestamp_ns)));
  const store = {
    recorded: true,
    windowSeconds: 5,
    exgSampleRate: 250,
    exgRings,
    exgTimestampRing: timestamps,
    latestExgSampleIndex: rows.length ? BigInt(rows.length - 1) : null,
    latestExgTimestampNs: rows.length ? BigInt(rows.at(-1).timestamp_ns) : null,
    accRings: [],
    accTimestampRing: new TypedRing(1, BigInt64Array, 0n),
    latestAccSampleIndex: null,
    reset() {},
  };
  reviewWaveformStores.set(session, store);
  return store;
}

export class ReviewController {
  constructor({
    api,
    video,
    onModeChange = () => {},
    onSession = () => {},
    onSessionLoading = () => {},
    onSessions = () => {},
    onModels = () => {},
    onPlayhead = () => {},
    videoUrl = (key) => `/api/v1/review/sessions/${encodeURIComponent(key)}/video?format=h264-v1`,
    requestFrame = (callback) => globalThis.requestAnimationFrame?.(callback) ?? null,
    cancelFrame = (frameId) => globalThis.cancelAnimationFrame?.(frameId),
  }) {
    this.api = api;
    this.video = video;
    this.onModeChange = onModeChange;
    this.onSession = onSession;
    this.onSessionLoading = onSessionLoading;
    this.onSessions = onSessions;
    this.onModels = onModels;
    this.onPlayhead = onPlayhead;
    this.videoUrl = videoUrl;
    this.requestFrame = requestFrame;
    this.cancelFrame = cancelFrame;
    this.mode = 'live';
    this.sessions = [];
    this.models = [];
    this.session = null;
    this.sessionKey = null;
    this.playheadNs = null;
    this.pendingSeekNs = null;
    this.enabledModels = new Set();
    this.pendingModels = new Map();
    this.replayCache = new Map();
    this.liveSeries = new Map();
    this.initialized = false;
    this.modelsLoaded = false;
    this.autoplayed = false;
    this.selectionVersion = 0;
    this.waveformVersion = 0;
    this.activationVersion = 0;
    this.playbackFrameId = null;
    this._playbackTick = this._playbackTick.bind(this);
  }

  async loadModels() {
    if (this.modelsLoaded) return;
    this.models = await this.api('/review/models');
    this.models.forEach((model) => {
      if (model.enabled) this.enabledModels.add(model.model_id);
    });
    this.modelsLoaded = true;
    this.onModels(this.models);
  }

  async refreshSessions() {
    this.sessions = await this.api('/review/sessions');
    this.onSessions(this.sessions);
    return this.sessions;
  }

  async activate(mode, { sessionKey = null, timestampNs = null } = {}) {
    if (!['live', 'review', 'preprocessing'].includes(mode)) throw new Error(`unknown dashboard mode: ${mode}`);
    const activationVersion = ++this.activationVersion;
    if (mode === 'review') {
      this.mode = mode;
      this.onModeChange(mode);
      await this.loadModels();
      if (activationVersion !== this.activationVersion) return;
      await this.refreshSessions();
      if (activationVersion !== this.activationVersion) return;
      if (sessionKey !== null) {
        await this.selectSession(sessionKey, false, timestampNs);
      } else if (!this.session && this.sessions.length) {
        await this.selectSession(this.sessions[0].session_key, true);
      } else if (this.session) {
        await this.refreshWaveform();
      }
    } else {
      if (this.mode === 'review') {
        this.stopPlaybackSync();
        this.video?.pause();
      }
      this.selectionVersion += 1;
      this.mode = mode;
      this.onModeChange(mode);
    }
  }

  async selectSession(sessionKey, autoplay = false, timestampNs = null) {
    const version = ++this.selectionVersion;
    this.stopPlaybackSync();
    this.video?.pause();
    this.sessionKey = sessionKey;
    this.session = null;
    this.playheadNs = null;
    this.pendingSeekNs = timestampNs === null ? null : Number(timestampNs);
    if (this.video) {
      this.video.muted = true;
      this.video.src = this.videoUrl(sessionKey);
      this.video.currentTime = 0;
    }
    this.onSessionLoading(sessionKey);
    const loaded = await this.api(`/review/sessions/${encodeURIComponent(sessionKey)}`);
    if (version !== this.selectionVersion) return null;
    this.session = loaded;
    const frames = this.session.camera_frames || [];
    this.playheadNs = this.pendingSeekNs ?? (frames.length
      ? Number(frames[0].timestamp_ns)
      : Number(this.session.started_epoch_ns || 0));
    this.onSession(this.session);
    if (this.video?.readyState >= 1) this.videoMetadataReady();
    this.onPlayhead(this.playheadNs, this.session);
    if (autoplay && this.mode === 'review' && !this.autoplayed && this.video) {
      this.autoplayed = true;
      await this.video.play();
      this.startPlaybackSync();
    }
    for (const modelId of this.enabledModels) {
      if (version !== this.selectionVersion) return null;
      await this._loadReplay(modelId);
      if (version !== this.selectionVersion) return null;
      this.onPlayhead(this.playheadNs, this.session);
    }
    return this.session;
  }

  videoMetadataReady() {
    if (!this.video || !this.session) return;
    this.video.playbackRate = correctedPlaybackRate(
      this.session.camera_frames,
      this.video.duration,
    );
    if (this.pendingSeekNs !== null) {
      const timestampNs = this.pendingSeekNs;
      this.pendingSeekNs = null;
      void this.seek(timestampNs);
    }
  }

  async refreshWaveform() {
    if (!this.session || this.mode !== 'review') return;
    const selectionVersion = this.selectionVersion;
    const waveformVersion = ++this.waveformVersion;
    const loaded = await this.api(`/review/sessions/${encodeURIComponent(this.sessionKey)}`);
    if (
      selectionVersion !== this.selectionVersion
      || waveformVersion !== this.waveformVersion
      || this.mode !== 'review'
    ) return;
    this.session = loaded;
    this.onSession(this.session);
    this.onPlayhead(this.playheadNs, this.session);
  }

  syncFromVideo() {
    if (this.mode !== 'review' || !this.video || !this.session || this.pendingSeekNs !== null) return;
    const timestamp = timestampForMediaTime(
      this.session.camera_frames,
      this.video.currentTime,
      this.video.duration,
    );
    if (timestamp !== null) this.setPlayhead(timestamp);
  }

  _playbackTick() {
    this.playbackFrameId = null;
    if (this.mode !== 'review' || !this.video || this.video.paused) return;
    this.syncFromVideo();
    this.startPlaybackSync();
  }

  startPlaybackSync() {
    if (
      this.playbackFrameId !== null
      || this.mode !== 'review'
      || !this.video
      || this.video.paused
    ) return;
    const frameId = this.requestFrame(this._playbackTick);
    if (frameId !== null && frameId !== undefined) this.playbackFrameId = frameId;
  }

  stopPlaybackSync() {
    if (this.playbackFrameId === null) return;
    this.cancelFrame(this.playbackFrameId);
    this.playbackFrameId = null;
  }

  setPlayhead(timestampNs) {
    this.playheadNs = Number(timestampNs);
    this.onPlayhead(this.playheadNs, this.session);
  }

  async seek(timestampNs) {
    if (!this.video || !this.session) return;
    const wasPlaying = !this.video.paused;
    const frames = this.session.camera_frames || [];
    if (!frames.length) return;
    const target = Math.max(
      Number(frames[0].timestamp_ns),
      Math.min(Number(frames.at(-1).timestamp_ns), Number(timestampNs)),
    );
    this.stopPlaybackSync();
    this.video.pause();
    this.video.currentTime = mediaTimeForTimestamp(frames, target, this.video.duration);
    this.setPlayhead(target);
    if (wasPlaying) {
      await this.video.play();
      this.startPlaybackSync();
    }
  }

  async skip(seconds) {
    if (!this.session) return;
    await this.seek(Number(this.playheadNs) + Number(seconds) * 1_000_000_000);
  }

  async togglePlayback() {
    if (!this.video) return;
    if (this.video.paused) {
      await this.video.play();
      this.startPlaybackSync();
    } else {
      this.stopPlaybackSync();
      this.video.pause();
    }
  }

  async _loadReplay(modelId) {
    const key = `${this.sessionKey}\0${modelId}`;
    if (!this.replayCache.has(key)) {
      this.replayCache.set(key, await this.api(
        `/review/sessions/${encodeURIComponent(this.sessionKey)}/models/${encodeURIComponent(modelId)}`,
      ));
    }
    return this.replayCache.get(key);
  }

  async setModelEnabled(modelId, enabled) {
    if (this.pendingModels.has(modelId)) return this.pendingModels.get(modelId).promise;
    const promise = (async () => {
      try {
        await this.api(`/review/models/${encodeURIComponent(modelId)}/state`, {
          method: 'PUT', body: JSON.stringify({ enabled }),
        });
        if (enabled) {
          this.enabledModels.add(modelId);
          // Reflect the enabled state before a full-session replay finishes.
          this.onModels(this.models);
          if (this.mode === 'review' && this.sessionKey) await this._loadReplay(modelId);
        } else {
          this.enabledModels.delete(modelId);
        }
      } finally {
        this.pendingModels.delete(modelId);
        this.onModels(this.models);
      }
    })();
    this.pendingModels.set(modelId, { enabled, promise });
    this.onModels(this.models);
    return promise;
  }

  replayFor(modelId) {
    return this.replayCache.get(`${this.sessionKey}\0${modelId}`) || null;
  }

  onLiveModelEvent(modelId, payload) {
    const series = this.liveSeries.get(modelId) || [];
    series.push(payload);
    const cutoff = Number(payload.timestamp_ns) - 5_000_000_000;
    this.liveSeries.set(
      modelId,
      series.filter((item) => Number(item.timestamp_ns) >= cutoff),
    );
  }
}
