import { createCameraOverlay } from './camera_overlay.js';
import { FrameLoop } from './waveform_renderer.js';
import {
  correctedPlaybackRate, mediaTimeForTimestamp, nearestFrameIndex, timestampForMediaTime,
} from './review_timeline.js';

export class EpochPreview {
  constructor({ root, api, overlay = null, requestFrame, cancelFrame, cameraVisible = false }) {
    this.root = root;
    this.api = api;
    this.video = root.querySelector('#epoch-preview-video');
    this.title = root.querySelector('#epoch-preview-title');
    this.status = root.querySelector('#epoch-preview-status');
    this.playButton = root.querySelector('#epoch-preview-play');
    this.cameraButton = root.querySelector('#epoch-preview-camera');
    this.progress = root.querySelector('#epoch-preview-progress');
    this.riseMarker = root.querySelector('#epoch-preview-rise-marker');
    this.riseTime = root.querySelector('#epoch-preview-rise-time');
    this.time = root.querySelector('#epoch-preview-time');
    this.overlay = overlay ?? createCameraOverlay({ canvas: root.querySelector('#epoch-preview-overlay') });
    this.overlay.setMode('review');
    this.cache = new Map();
    this.selectionVersion = 0;
    this.active = false;
    this.window = null;
    this.session = null;
    this.sessionKey = null;
    this.pendingSeek = false;
    this.setCameraVisible(cameraVisible);
    this.loop = new FrameLoop({
      draw: () => this.sync(),
      ...(requestFrame ? { requestFrame } : {}),
      ...(cancelFrame ? { cancelFrame } : {}),
    });
    this.video.addEventListener('loadedmetadata', () => this.metadataReady());
    this.video.addEventListener('play', () => {
      this.playButton.textContent = 'PAUSE';
      if (this.active) this.loop.start();
    });
    this.video.addEventListener('pause', () => {
      this.loop.stop();
      this.playButton.textContent = 'PLAY';
    });
    this.video.addEventListener('timeupdate', () => this.sync());
    this.video.addEventListener('seeked', () => this.sync());
    this.video.addEventListener('ended', () => this.loop.stop());
    this.video.addEventListener('error', () => this.showError(new Error('無法播放此 epoch 的錄製影像。')));
    this.playButton.addEventListener('click', () => {
      if (this.video.paused) void this.play().catch((error) => this.showError(error));
      else this.video.pause();
    });
    this.progress.addEventListener('input', () => {
      this.seek(Number(this.window.timestamp_ns) + Number(this.progress.value) * 1_000_000_000);
    });
    this.cameraButton.addEventListener('click', () => this.toggleCamera());
    this.resizeObserver = new ResizeObserver(() => this.sync());
    this.resizeObserver.observe(root);
  }

  activate() {
    this.active = true;
    this.sync();
  }

  deactivate() {
    this.active = false;
    this.video.pause();
    this.loop.stop();
  }

  clear() {
    this.selectionVersion += 1;
    this.video.pause();
    this.loop.stop();
    this.window = null;
    this.session = null;
    this.sessionKey = null;
    this.pendingSeek = false;
    this.video.removeAttribute('src');
    this.video.load();
    this.title.textContent = 'SELECT AN EPOCH';
    this.playButton.disabled = true;
    this.playButton.textContent = 'PLAY';
    this.progress.disabled = true;
    this.progress.min = '0';
    this.progress.max = '0';
    this.progress.value = '0';
    this.riseMarker.hidden = true;
    this.riseTime.textContent = '';
    this.time.textContent = 't = 0.00 S';
    this.status.textContent = 'CLICK FAST VIEW ON AN EPOCH';
    this.status.classList.remove('warning');
    this.overlay.setRecordedPose([]);
  }

  isSelected(window) {
    return this.window?.session_key === window.session_key
      && this.window?.timestamp_ns === window.timestamp_ns
      && this.window?.event_index === window.event_index;
  }

  renderTitle() {
    this.title.textContent = `${this.window.display_name ?? this.window.session_key} · EPOCH ${this.window.event_index}`;
  }

  async renameSession(oldKey, renamed) {
    this.cache.delete(oldKey);
    if (this.window?.session_key !== oldKey) return;
    const timestampNs = this.session ? this.playheadNs : this.initialTimestampNs;
    await this.select({ ...this.window, ...renamed }, { timestampNs, autoplay: false });
  }

  async select(window, { timestampNs = null, autoplay = true } = {}) {
    const version = ++this.selectionVersion;
    this.video.pause();
    this.loop.stop();
    this.window = window;
    this.initialTimestampNs = timestampNs;
    this.autoplay = autoplay;
    this.session = null;
    this.playButton.disabled = true;
    this.progress.disabled = true;
    this.riseMarker.hidden = true;
    this.riseTime.textContent = '';
    this.overlay.setRecordedPose([]);
    this.renderTitle();
    this.status.textContent = 'LOADING EPOCH…';
    this.status.classList.remove('warning');
    try {
      const key = window.session_key;
      if (!this.cache.has(key)) {
        this.cache.set(key, this.api(`/review/sessions/${encodeURIComponent(key)}/camera`));
      }
      const session = await this.cache.get(key);
      if (version !== this.selectionVersion) return;
      this.session = session;
      const frames = session.camera_frames;
      const onset = Number(window.timestamp_ns);
      this.startNs = Math.max(Number(frames[0].timestamp_ns), onset + window.start_seconds * 1_000_000_000);
      this.endNs = Math.min(Number(frames.at(-1).timestamp_ns), onset + window.end_seconds * 1_000_000_000);
      this.progress.min = String((this.startNs - onset) / 1_000_000_000);
      this.progress.max = String((this.endNs - onset) / 1_000_000_000);
      this.riseMarker.style.left = `${(onset - this.startNs) / (this.endNs - this.startNs) * 100}%`;
      this.riseMarker.hidden = onset < this.startNs || onset > this.endNs;
      const eventName = window.event_name ?? '起立';
      this.riseMarker.textContent = `${eventName} t = 0`;
      this.riseTime.textContent = `${eventName} t = 0.00 S · 影片 ${((onset - Number(frames[0].timestamp_ns)) / 1_000_000_000).toFixed(2)} S`;
      this.pendingSeek = true;
      if (this.sessionKey !== key) {
        this.sessionKey = key;
        this.video.src = `/api/v1/review/sessions/${encodeURIComponent(key)}/video?format=h264-v1`;
      }
      this.metadataReady();
    } catch (error) {
      this.cache.delete(window.session_key);
      if (version === this.selectionVersion) this.showError(error);
    }
  }

  metadataReady() {
    if (!this.session || !this.pendingSeek || this.video.readyState < 1) return;
    this.pendingSeek = false;
    this.video.playbackRate = correctedPlaybackRate(this.session.camera_frames, this.video.duration);
    this.seek(this.initialTimestampNs ?? this.startNs);
    this.playButton.disabled = false;
    this.progress.disabled = false;
    this.status.textContent = 'RECORDED · TIMESTAMP ALIGNED';
    if (this.active && this.autoplay) void this.play().catch((error) => this.showError(error));
  }

  async play() {
    if (this.playheadNs >= this.endNs) this.seek(this.startNs);
    await this.video.play();
    if (!this.active) this.video.pause();
  }

  seek(timestampNs) {
    const target = Math.max(this.startNs, Math.min(this.endNs, timestampNs));
    this.video.currentTime = mediaTimeForTimestamp(this.session.camera_frames, target, this.video.duration);
    this.render(target);
  }

  sync() {
    if (!this.active || !this.session || this.pendingSeek) return;
    const timestamp = timestampForMediaTime(this.session.camera_frames, this.video.currentTime, this.video.duration);
    if (timestamp >= this.endNs && !this.video.paused) {
      this.video.pause();
      this.seek(this.endNs);
    } else this.render(Math.max(this.startNs, Math.min(this.endNs, timestamp)));
  }

  render(timestampNs) {
    this.playheadNs = timestampNs;
    const relative = (timestampNs - Number(this.window.timestamp_ns)) / 1_000_000_000;
    this.progress.value = String(relative);
    const displaySeconds = Number(relative.toFixed(2));
    this.time.textContent = `t = ${displaySeconds >= 0 ? '+' : ''}${displaySeconds.toFixed(2)} S`;
    const timeline = this.session.body_timeline;
    const index = nearestFrameIndex(timeline, timestampNs);
    this.overlay.setRecordedPose(index >= 0 ? timeline[index].pose_landmarks : []);
  }

  toggleCamera() {
    this.setCameraVisible(!this.cameraVisible);
  }

  setCameraVisible(visible) {
    this.cameraVisible = visible;
    this.root.classList.toggle('camera-visible', this.cameraVisible);
    this.cameraButton.textContent = this.cameraVisible ? 'HIDE VIDEO' : 'SHOW VIDEO';
    this.cameraButton.setAttribute('aria-pressed', String(this.cameraVisible));
  }

  showError(error) {
    this.video.pause();
    this.loop.stop();
    this.status.textContent = error.message;
    this.status.classList.add('warning');
  }
}
