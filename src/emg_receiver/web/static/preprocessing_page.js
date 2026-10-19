import {
  EXG_CHANNELS, SIGNAL_COLORS, amplitudeRange, clippedSampleCount, drawAlignedWaveform,
  zoomAmplitudeRange,
} from './aligned_waveform.js?v=20261019-3';

const PIPELINE_DETAILS = {
  raw: '原始 CH1–CH4，保留各通道直流位準，未套用 preprocessing。',
  display_bandpass: '顯示用 4 階 causal bandpass；此處的參數只用於本頁比較。',
  model: '既有模型流程：5 秒 trailing median 去基線 → 5–70 Hz causal bandpass。最初 5 秒尚未產生的輸出留白。',
};

export class PreprocessingPage {
  constructor({ root, api, getDisplayFilter, onReview }) {
    this.root = root;
    this.api = api;
    this.getDisplayFilter = getDisplayFilter;
    this.onReview = onReview;
    this.form = root.querySelector('#preprocessing-form');
    this.pipeline = root.querySelector('#preprocessing-pipeline');
    this.detail = root.querySelector('#preprocessing-detail');
    this.bandpass = root.querySelector('#preprocessing-bandpass');
    this.low = root.querySelector('#preprocessing-low');
    this.high = root.querySelector('#preprocessing-high');
    this.sources = root.querySelector('#preprocessing-sessions');
    this.events = root.querySelector('#preprocessing-events');
    this.status = root.querySelector('#preprocessing-status');
    this.count = root.querySelector('#preprocessing-count');
    this.scale = root.querySelector('#preprocessing-shared-scale');
    this.rangeMode = root.querySelector('#preprocessing-y-range');
    this.plotControls = [...root.querySelectorAll('[data-preprocessing-signal]')];
    this.selectedSessions = new Set();
    this.windows = [];
    this.charts = new Map();
    this.zooms = new WeakMap();
    this.visibleCanvases = new Set();
    this.loaded = false;
    this.requestVersion = 0;
    this.initialized = false;
    this.observer = new IntersectionObserver((entries) => {
      for (const entry of entries) {
        if (entry.isIntersecting) {
          this.visibleCanvases.add(entry.target);
          this.draw(entry.target);
        } else this.visibleCanvases.delete(entry.target);
      }
    }, { root: this.events, rootMargin: '150px' });
    this.resizeObserver = new ResizeObserver(() => this.drawVisible());
    this.resizeObserver.observe(this.events);
    this.form.addEventListener('submit', (event) => {
      event.preventDefault();
      void this.apply();
    });
    this.pipeline.addEventListener('change', () => {
      this.renderPipeline();
      void this.apply();
    });
    this.sources.addEventListener('change', () => { void this.apply(); });
    this.low.addEventListener('change', () => { void this.apply(); });
    this.high.addEventListener('change', () => { void this.apply(); });
    this.scale.addEventListener('change', () => this.updatePlotOptions());
    this.rangeMode.addEventListener('change', () => this.updatePlotOptions());
    this.plotControls.forEach((control) => {
      control.closest('label').style.setProperty('--signal-color', SIGNAL_COLORS[control.dataset.preprocessingSignal]);
      control.addEventListener('change', () => this.updatePlotOptions());
    });
    root.querySelector('#preprocessing-select-all').addEventListener('click', () => this.selectAll(true));
    root.querySelector('#preprocessing-select-none').addEventListener('click', () => this.selectAll(false));
    this.renderPipeline();
    this.updatePlotOptions();
  }

  renderPipeline() {
    this.bandpass.hidden = this.pipeline.value !== 'display_bandpass';
    this.bandpass.disabled = this.bandpass.hidden;
    this.detail.textContent = PIPELINE_DETAILS[this.pipeline.value];
  }

  selectAll(checked) {
    this.sources.querySelectorAll('input').forEach((control) => { control.checked = checked; });
    void this.apply();
  }

  async activate() {
    try {
      if (!this.initialized) {
        const filter = this.getDisplayFilter() || {};
        this.low.value = filter.low_hz ?? 0.5;
        this.high.value = filter.high_hz ?? 40;
        this.initialized = true;
      }
      this.selectedSessions = this.loaded ? this.selectedKeys() : this.selectedSessions;
      const sessions = await this.api('/preprocessing/sessions');
      this.sources.replaceChildren(...sessions.map((session) => {
        const label = document.createElement('label');
        const control = document.createElement('input');
        control.type = 'checkbox';
        control.value = session.session_key;
        control.checked = this.selectedSessions.has(session.session_key);
        const name = document.createElement('span');
        name.textContent = session.session_key;
        const count = document.createElement('small');
        count.textContent = `${session.rise_count} RISES`;
        label.append(control, name, count);
        return label;
      }));
      if (!this.loaded) await this.apply();
      else this.drawVisible();
    } catch (error) {
      this.status.textContent = error.message;
      this.status.classList.add('warning');
    }
  }

  selectedKeys() {
    return new Set([...this.sources.querySelectorAll('input:checked')].map((control) => control.value));
  }

  async apply() {
    const version = ++this.requestVersion;
    const selected = [...this.selectedKeys()];
    const query = new URLSearchParams({ pipeline: this.pipeline.value });
    if (this.pipeline.value === 'display_bandpass') {
      query.set('low_hz', this.low.value);
      query.set('high_hz', this.high.value);
    }
    this.form.setAttribute('aria-busy', 'true');
    this.status.classList.remove('warning');
    this.status.textContent = 'PROCESSING SESSIONS…';
    try {
      const sessions = await Promise.all(selected.map((key) => this.api(
        `/preprocessing/sessions/${encodeURIComponent(key)}?${query}`,
      )));
      if (version !== this.requestVersion) return;
      this.windows = sessions.flatMap((session) => session.windows.map((window) => ({
        ...window, session_key: session.session_key,
      })));
      this.selectedSessions = new Set(selected);
      this.loaded = true;
      this.renderWindows();
      const label = this.pipeline.selectedOptions[0].textContent;
      this.status.textContent = `${label} · ${selected.length} SESSIONS · RAW DATA UNCHANGED`;
    } catch (error) {
      if (version !== this.requestVersion) return;
      this.status.textContent = error.message;
      this.status.classList.add('warning');
    } finally {
      if (version === this.requestVersion) this.form.setAttribute('aria-busy', 'false');
    }
  }

  renderWindows() {
    this.observer.disconnect();
    this.visibleCanvases.clear();
    this.charts.clear();
    this.count.textContent = `${this.windows.length} RISE WINDOWS`;
    const cards = this.windows.map((window, index) => {
      const article = document.createElement('article');
      article.className = 'aligned-event';
      const heading = document.createElement('h3');
      heading.textContent = `${String(index + 1).padStart(2, '0')} · ${window.session_key} · RISE ${window.event_index}`;
      const reviewButton = document.createElement('button');
      reviewButton.type = 'button';
      reviewButton.className = 'aligned-event-review';
      reviewButton.textContent = '在 Review 查看';
      reviewButton.setAttribute('aria-label', `在 Review 查看 ${window.session_key} 第 ${window.event_index} 次起立`);
      reviewButton.addEventListener('click', () => this.onReview(window.session_key, window.timestamp_ns));
      const header = document.createElement('div');
      header.className = 'aligned-event-heading';
      const zoomLabel = document.createElement('label');
      zoomLabel.className = 'aligned-event-zoom';
      const zoom = document.createElement('select');
      zoom.setAttribute('aria-label', `第 ${window.event_index} 次起立 Y 軸放大`);
      for (const factor of [1, 2, 4, 8]) {
        const option = document.createElement('option');
        option.value = String(factor);
        option.textContent = `×${factor}`;
        zoom.append(option);
      }
      zoomLabel.append('Y ', zoom);
      const actions = document.createElement('div');
      actions.className = 'aligned-event-actions';
      actions.append(zoomLabel, reviewButton);
      header.append(heading, actions);
      const canvas = document.createElement('canvas');
      canvas.className = 'aligned-event-canvas';
      canvas.width = 1;
      canvas.height = 1;
      zoom.addEventListener('change', () => {
        this.zooms.set(canvas, Number(zoom.value));
        this.draw(canvas);
      });
      canvas.setAttribute('role', 'img');
      canvas.setAttribute('aria-label', `${window.session_key} rise ${window.event_index}: CH1–CH4 and hip angle from t−2 to t+3 seconds`);
      const caption = document.createElement('p');
      caption.textContent = `t = ${window.timestamp_ns} ns · ${window.time_s.length} EXG SAMPLES`;
      article.append(header, canvas, caption);
      this.charts.set(canvas, window);
      return article;
    });
    if (!cards.length) {
      const empty = document.createElement('p');
      empty.className = 'preprocessing-empty';
      empty.textContent = '請勾選含起立事件的 session，波形會自動顯示。';
      cards.push(empty);
    }
    this.events.replaceChildren(...cards);
    this.events.scrollTop = 0;
    this.updatePlotOptions();
    for (const canvas of this.charts.keys()) this.observer.observe(canvas);
  }

  updatePlotOptions() {
    const enabled = new Set(this.plotControls.filter((control) => control.checked)
      .map((control) => control.dataset.preprocessingSignal));
    this.channels = EXG_CHANNELS.filter((channel) => enabled.has(channel));
    this.showAngle = enabled.has('angle');
    this.coverage = this.rangeMode.value === 'full' ? 1 : 0.98;
    this.sharedRange = this.scale.checked
      ? amplitudeRange(this.windows, this.channels, this.coverage) : null;
    for (const zoom of this.events.querySelectorAll('.aligned-event-zoom select')) {
      zoom.disabled = this.scale.checked;
      if (this.scale.checked) zoom.value = '1';
    }
    if (this.scale.checked) this.zooms = new WeakMap();
    this.drawVisible();
  }

  draw(canvas) {
    if (this.root.hidden) return;
    const window = this.charts.get(canvas);
    if (!window) return;
    const range = zoomAmplitudeRange(
      this.scale.checked ? this.sharedRange : amplitudeRange([window], this.channels, this.coverage),
      this.zooms.get(canvas) || 1,
    );
    drawAlignedWaveform(canvas, window, {
      range,
      channels: this.channels, showAngle: this.showAngle,
    });
    const clipped = clippedSampleCount(window, this.channels, range);
    const caption = canvas.closest('.aligned-event').querySelector('p');
    caption.textContent = `t = ${window.timestamp_ns} ns · ${window.time_s.length} EXG SAMPLES`
      + (clipped ? ` · Y 軸外 ${clipped} 點` : '');
  }

  drawVisible() {
    for (const canvas of this.visibleCanvases) this.draw(canvas);
  }
}
