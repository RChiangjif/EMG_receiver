import { TypedRing } from './waveform_stream.js';
import { FrameLoop } from './waveform_renderer.js';
import {
  correctedPlaybackRate,
  mediaTimeForTimestamp,
  timestampForMediaTime,
} from './review_timeline.js';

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
    reset() {},
  };
  reviewWaveformStores.set(session, store);
  return store;
}

export class ReviewController {
  constructor({
    api,
    video,
    getDisplayFilter = () => null,
    initialSelection = null,
    onModeChange = () => {},
    onSession = () => {},
    onSessionLoading = () => {},
    onSessions = () => {},
    onModels = () => {},
    onBaseline = () => {},
    onPlayhead = () => {},
    videoUrl = (key) => `/api/v1/review/sessions/${encodeURIComponent(key)}/video?format=h264-v1`,
    requestFrame = (callback) => globalThis.requestAnimationFrame?.(callback) ?? null,
    cancelFrame = (frameId) => globalThis.cancelAnimationFrame?.(frameId),
    monotonicNow = () => performance.now(),
  }) {
    this.api = api;
    this.video = video;
    this.getDisplayFilter = getDisplayFilter;
    this.onModeChange = onModeChange;
    this.onSession = onSession;
    this.onSessionLoading = onSessionLoading;
    this.onSessions = onSessions;
    this.onModels = onModels;
    this.onBaseline = onBaseline;
    this.baselineEnabled = true;
    this.baselineCache = new Map();
    this.onPlayhead = onPlayhead;
    this.videoUrl = videoUrl;
    this.monotonicNow = monotonicNow;
    this.playbackClock = null;
    // Firefox can repeat currentTime for several video frames. Anchor to media
    // events and advance between them using the monotonic presentation clock.
    video?.addEventListener?.('playing', () => this.anchorPlaybackClock(true));
    for (const event of ['pause', 'waiting', 'seeking', 'ended', 'emptied']) {
      video?.addEventListener?.(event, () => this.anchorPlaybackClock(false));
    }
    for (const event of ['seeked', 'ratechange']) {
      video?.addEventListener?.(event, () => this.anchorPlaybackClock(
        !video.paused && !video.seeking && video.readyState >= video.HAVE_FUTURE_DATA,
      ));
    }
    this.mode = 'live';
    this.sessions = [];
    this.models = [];
    this.session = null;
    this.sessionKey = initialSelection?.session_key ?? null;
    this.playheadNs = initialSelection?.playhead_ns ?? null;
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
    this.playbackLoop = new FrameLoop({
      draw: () => this.syncFromVideo(),
      requestFrame,
      cancelFrame,
    });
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

  forgetSession(sessionKey) {
    this.baselineCache.delete(sessionKey);
    this.sessions = this.sessions.filter((item) => item.session_key !== sessionKey);
    for (const key of this.replayCache.keys()) {
      if (key.startsWith(`${sessionKey}\0`)) this.replayCache.delete(key);
    }
    if (this.sessionKey === sessionKey) {
      this.selectionVersion += 1;
      this.waveformVersion += 1;
      this.stopPlaybackSync();
      this.video?.pause();
      this.video?.removeAttribute('src');
      this.video?.load();
      this.anchorPlaybackClock(false);
      this.session = null;
      this.sessionKey = null;
      this.playheadNs = null;
      this.pendingSeekNs = null;
    }
    this.onSessions(this.sessions);
  }

  renameSession(oldKey, renamed) {
    const sessions = this.sessions.map((item) => item.session_key === oldKey ? { ...item, ...renamed } : item);
    const selected = this.sessionKey === oldKey;
    const playheadNs = this.playheadNs;
    this.forgetSession(oldKey);
    this.sessions = sessions;
    if (selected) {
      this.sessionKey = renamed.session_key;
      this.playheadNs = playheadNs;
    }
    this.onSessions(this.sessions);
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
        const savedSession = this.sessions.find((session) => session.session_key === this.sessionKey);
        if (savedSession) await this.selectSession(savedSession.session_key, false, this.playheadNs);
        else await this.selectSession(this.sessions[0].session_key, true);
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

  sessionPath(sessionKey) {
    const path = `/review/sessions/${encodeURIComponent(sessionKey)}`;
    const filter = this.getDisplayFilter();
    return filter ? `${path}?${new URLSearchParams(filter)}` : path;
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
    const loaded = await this.api(this.sessionPath(sessionKey));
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
      if (version !== this.selectionVersion) return null;
      this.startPlaybackSync();
    }
    if (this.baselineEnabled) {
      await this._loadBaseline(this.session);
      if (version !== this.selectionVersion) return null;
      this.onBaseline();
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
    const loaded = await this.api(this.sessionPath(this.sessionKey));
    if (
      selectionVersion !== this.selectionVersion
      || waveformVersion !== this.waveformVersion
      || this.mode !== 'review'
    ) return;
    this.session = loaded;
    this.onSession(this.session);
    this.onPlayhead(this.playheadNs, this.session);
  }

  anchorPlaybackClock(playing) {
    this.playbackClock = playing ? {
      mediaTime: this.video.currentTime,
      startedMs: this.monotonicNow(),
      rate: this.video.playbackRate,
    } : null;
  }

  playbackMediaTime() {
    if (!this.playbackClock || this.video.paused || this.video.seeking) return this.video.currentTime;
    const { mediaTime, startedMs, rate } = this.playbackClock;
    return mediaTime + (this.monotonicNow() - startedMs) / 1000 * rate;
  }

  syncFromVideo() {
    if (this.mode !== 'review' || !this.video || !this.session || this.pendingSeekNs !== null) return;
    const timestamp = timestampForMediaTime(
      this.session.camera_frames,
      this.playbackMediaTime(),
      this.video.duration,
    );
    if (timestamp !== null) this.setPlayhead(timestamp);
  }

  startPlaybackSync() {
    if (
      this.mode !== 'review'
      || !this.video
      || this.video.paused
    ) return;
    this.playbackLoop.start();
  }

  stopPlaybackSync() {
    this.playbackLoop.stop();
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

  baselineSamples() {
    return this.session?.plugin_timelines?.baseline
      ?? this.baselineCache.get(this.sessionKey)
      ?? [];
  }

  async _loadBaseline(session) {
    const key = session.session_key;
    if (session.plugin_timelines?.baseline !== undefined || this.baselineCache.has(key)) return;
    this.baselineCache.set(key, await this.api(
      `/review/sessions/${encodeURIComponent(key)}/baseline`,
    ));
  }

  async setBaselineEnabled(enabled) {
    this.baselineEnabled = enabled;
    if (enabled && this.session) await this._loadBaseline(this.session);
    this.onBaseline();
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
