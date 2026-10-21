import {
  DEFAULT_EMG_RANGE, EXG_CHANNELS, FEATURE_STYLES, SIGNAL_COLORS, amplitudeRange, clippedSampleCount, drawAlignedWaveform,
  zoomAmplitudeRange,
} from './aligned_waveform.js';
import { EpochPreview } from './epoch_preview.js';

const PIPELINE_DETAILS = {
  raw: '原始 CH1–CH4，保留各通道直流位準，未套用 preprocessing。',
  display_bandpass: '顯示用 4 階 causal bandpass；此處的參數只用於本頁比較。',
  model: '既有模型流程：5 秒 trailing median 去基線 → 5–70 Hz causal bandpass。最初 5 秒尚未產生的輸出留白。',
};

export class PreprocessingPage {
  constructor({ root, api, getDisplayFilter, onReview, onSessionDeleted = () => {}, onSessionRenamed = () => {}, preferences }) {
    this.root = root;
    this.api = api;
    this.getDisplayFilter = getDisplayFilter;
    this.onReview = onReview;
    this.onSessionDeleted = onSessionDeleted;
    this.onSessionRenamed = onSessionRenamed;
    this.preferences = preferences;
    const saved = preferences.get('preprocessing');
    this.savedPreview = saved.preview ?? null;
    this.preview = new EpochPreview({
      root: root.querySelector('#preprocessing-preview'), api, cameraVisible: saved.camera_visible ?? false,
    });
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
    this.windowRange = root.querySelector('#preprocessing-window-range');
    this.scale = root.querySelector('#preprocessing-shared-scale');
    this.rangeMode = root.querySelector('#preprocessing-y-range');
    this.rangeMode.querySelector('[value="fixed"]').textContent = `固定 ±${DEFAULT_EMG_RANGE[1] * 1000} mV`;
    this.plotControls = [...root.querySelectorAll('[data-preprocessing-signal]')];
    this.renderFeatureControls();
    this.featureControls = [...root.querySelectorAll('[data-preprocessing-feature]')];
    this.featureDetail = root.querySelector('#preprocessing-feature-detail');
    this.selectedSessions = new Set(saved.sessions ?? []);
    this.windows = [];
    this.charts = new Map();
    this.zooms = new WeakMap();
    this.visibleCanvases = new Set();
    this.loaded = false;
    this.requestVersion = 0;
    this.initialized = Boolean(saved.pipeline);
    this.pipeline.value = saved.pipeline ?? this.pipeline.value;
    this.low.value = saved.low_hz ?? this.low.value;
    this.high.value = saved.high_hz ?? this.high.value;
    for (const control of this.plotControls) {
      if (saved.signals) control.checked = saved.signals.includes(control.dataset.preprocessingSignal);
    }
    for (const control of this.featureControls) {
      if (saved.features) control.checked = saved.features.some(({ name, channel }) => (
        name === control.dataset.preprocessingFeature && channel === control.dataset.preprocessingChannel
      ));
    }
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
    this.featureControls.forEach((control) => {
      control.addEventListener('change', () => this.updatePlotOptions());
    });
    root.querySelector('#preprocessing-select-all').addEventListener('click', () => this.selectAll(true));
    root.querySelector('#preprocessing-select-none').addEventListener('click', () => this.selectAll(false));
    root.addEventListener('change', () => this.savePreferences());
    root.addEventListener('click', () => this.savePreferences());
    this.renderPipeline();
    this.updatePlotOptions();
  }

  renderFeatureControls() {
    const table = this.root.querySelector('#preprocessing-feature-channels');
    const head = document.createElement('thead');
    const header = document.createElement('tr');
    header.append(document.createElement('th'));
    for (const channel of EXG_CHANNELS) {
      const cell = document.createElement('th');
      cell.scope = 'col';
      cell.textContent = channel;
      cell.style.color = SIGNAL_COLORS[channel];
      header.append(cell);
    }
    head.append(header);
    const body = document.createElement('tbody');
    for (const [name, style] of Object.entries(FEATURE_STYLES)) {
      const row = document.createElement('tr');
      row.className = `preprocessing-feature-${name}`;
      const heading = document.createElement('th');
      heading.scope = 'row';
      heading.title = style.title;
      const line = document.createElement('i');
      line.setAttribute('aria-hidden', 'true');
      heading.append(line, style.label);
      row.append(heading);
      for (const channel of EXG_CHANNELS) {
        const cell = document.createElement('td');
        const label = document.createElement('label');
        const control = document.createElement('input');
        control.type = 'checkbox';
        control.dataset.preprocessingFeature = name;
        control.dataset.preprocessingChannel = channel;
        control.checked = name === 'rms';
        control.setAttribute('aria-label', `${style.label} ${channel}`);
        label.append(control);
        cell.append(label);
        row.append(cell);
      }
      body.append(row);
    }
    table.replaceChildren(head, body);
  }

  renderPipeline() {
    this.bandpass.hidden = this.pipeline.value !== 'display_bandpass';
    this.bandpass.disabled = this.bandpass.hidden;
    this.detail.textContent = PIPELINE_DETAILS[this.pipeline.value];
  }

  selectAll(checked) {
    this.sources.querySelectorAll('input').forEach((control) => { control.checked = checked; });
    void this.apply();
    this.savePreferences();
  }

  async activate() {
    this.rangeMode.value = 'fixed';
    this.scale.checked = false;
    this.zooms = new WeakMap();
    for (const zoom of this.events.querySelectorAll('.aligned-event-zoom select')) zoom.value = '1';
    this.updatePlotOptions();
    this.preview.activate();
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
        const row = document.createElement('div');
        row.className = 'preprocessing-session';
        row.dataset.sessionKey = session.session_key;
        const label = document.createElement('label');
        const control = document.createElement('input');
        control.type = 'checkbox';
        control.value = session.session_key;
        control.checked = this.selectedSessions.has(session.session_key);
        const name = document.createElement('span');
        name.textContent = session.display_name ?? session.session_key;
        const count = document.createElement('small');
        count.textContent = `${session.rise_count} RISES`;
        label.append(control, name, count);
        const rename = document.createElement('button');
        rename.type = 'button';
        rename.className = 'preprocessing-session-rename';
        rename.textContent = 'RENAME';
        rename.setAttribute('aria-label', `Rename ${name.textContent}`);
        rename.addEventListener('click', () => { void this.renameSession(session, name, rename); });
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'preprocessing-session-delete danger';
        remove.textContent = 'DELETE';
        remove.setAttribute('aria-label', `刪除 Session ${name.textContent}`);
        remove.addEventListener('click', () => { void this.deleteSession(session, row, remove); });
        const actions = document.createElement('div');
        actions.className = 'preprocessing-session-actions';
        actions.append(rename, remove);
        row.append(label, actions);
        return row;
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

  windowTitle(window, index) {
    return `${String(index + 1).padStart(2, '0')} · ${window.display_name ?? window.session_key} · ${window.event_label ?? 'RISE'} ${window.event_index}`;
  }

  async renameSession(session, name, button) {
    const displayName = globalThis.prompt('修改 Session 名稱', session.display_name ?? session.session_key);
    if (displayName === null) return;
    button.disabled = true;
    try {
      const oldKey = session.session_key;
      const renamed = await this.api(`/review/sessions/${encodeURIComponent(oldKey)}`, {
        method: 'PATCH', body: JSON.stringify({ display_name: displayName }),
      });
      const processing = this.form.getAttribute('aria-busy') === 'true';
      this.requestVersion += 1;
      this.form.setAttribute('aria-busy', 'false');
      Object.assign(session, renamed);
      const row = button.closest('.preprocessing-session');
      row.dataset.sessionKey = renamed.session_key;
      row.querySelector('input').value = renamed.session_key;
      if (this.selectedSessions.delete(oldKey)) this.selectedSessions.add(renamed.session_key);
      if (this.savedPreview?.session_key === oldKey) this.savedPreview.session_key = renamed.session_key;
      name.textContent = renamed.display_name;
      button.setAttribute('aria-label', `Rename ${renamed.display_name}`);
      row.querySelector('.preprocessing-session-delete')
        .setAttribute('aria-label', `刪除 Session ${renamed.display_name}`);
      this.onSessionRenamed(oldKey, renamed);
      await this.preview.renameSession(oldKey, renamed);
      for (const window of this.windows) {
        if (window.session_key === oldKey) Object.assign(window, renamed);
      }
      this.events.querySelectorAll('.aligned-event h3').forEach((heading, index) => {
        heading.textContent = this.windowTitle(this.windows[index], index);
      });
      this.savePreferences();
      if (processing) await this.apply();
      this.status.textContent = `已重新命名：${renamed.display_name}`;
      this.status.classList.remove('warning');
    } catch (error) {
      this.status.textContent = error.message;
      this.status.classList.add('warning');
    } finally {
      button.disabled = false;
    }
  }

  async deleteEpoch(window, button) {
    const label = `${window.display_name ?? window.session_key}\n${window.event_label ?? 'RISE'} ${window.event_index}\nt = ${window.timestamp_ns} ns`;
    if (!globalThis.confirm(`刪除這筆 label？\n\n${label}\n\n確認後會保存刪除結果，重新開啟也會套用。`)) return;
    button.disabled = true;
    try {
      const removed = await this.api(
        `/preprocessing/sessions/${encodeURIComponent(window.session_key)}/labels/${window.event_index}?timestamp_ns=${encodeURIComponent(window.timestamp_ns)}`,
        { method: 'DELETE' },
      );
      const matches = (item) => item?.session_key === removed.session_key
        && item.event_index === removed.event_index && item.timestamp_ns === removed.timestamp_ns;
      if (this.savedPreview?.session_key === removed.session_key && this.savedPreview.timestamp_ns === removed.timestamp_ns) {
        this.savedPreview = null;
      }
      this.removeWindows(matches);
      for (const item of this.windows) {
        if (item.session_key === removed.session_key && item.event_index > removed.event_index) item.event_index -= 1;
      }
      for (const row of this.sources.children) {
        if (row.dataset.sessionKey === removed.session_key) row.querySelector('small').textContent = `${removed.remaining_count} RISES`;
      }
      if (this.preview.window) this.preview.renderTitle();
      this.refreshWindows();
      this.savePreferences();
      this.status.textContent = `已刪除 label · ${removed.remaining_count} LABELS REMAIN IN SESSION`;
      this.status.classList.remove('warning');
    } catch (error) {
      this.status.textContent = error.message;
      this.status.classList.add('warning');
    } finally {
      button.disabled = false;
    }
  }

  async deleteSession(session, row, button) {
    const name = session.display_name ?? session.session_key;
    if (!globalThis.confirm(`刪除整個 Session？\n\n${name}\n\n將永久刪除此 Session 的 EMG、影片、姿態資料與所有 labels。`)) return;
    button.disabled = true;
    try {
      const removed = await this.api(`/review/sessions/${encodeURIComponent(session.session_key)}`, {
        method: 'DELETE',
      });
      const processing = this.form.getAttribute('aria-busy') === 'true';
      this.requestVersion += 1;
      this.form.setAttribute('aria-busy', 'false');
      this.selectedSessions.delete(removed.session_key);
      this.preview.cache.delete(removed.session_key);
      if (this.savedPreview?.session_key === removed.session_key) this.savedPreview = null;
      this.removeWindows((item) => item?.session_key === removed.session_key);
      row.remove();
      this.refreshWindows();
      this.savePreferences();
      this.onSessionDeleted(removed.session_key);
      if (processing) await this.apply();
      this.status.textContent = `已刪除 Session：${name}`;
      this.status.classList.remove('warning');
    } catch (error) {
      this.status.textContent = error.message;
      this.status.classList.add('warning');
    } finally {
      button.disabled = false;
    }
  }

  removeWindows(matches) {
    if (matches(this.preview.window)) this.preview.clear();
    for (const [canvas, item] of this.charts) {
      if (!matches(item)) continue;
      this.observer.unobserve(canvas);
      this.visibleCanvases.delete(canvas);
      this.zooms.delete(canvas);
      this.charts.delete(canvas);
      canvas.closest('.aligned-event').remove();
    }
    this.windows = this.windows.filter((item) => !matches(item));
  }

  refreshWindows() {
    this.events.querySelectorAll('.aligned-event h3').forEach((heading, index) => {
      heading.textContent = this.windowTitle(this.windows[index], index);
    });
    this.count.textContent = `${this.windows.length} RISE WINDOWS`;
    if (!this.windows.length) this.renderWindows();
    else this.updatePlotOptions();
  }

  deactivate() {
    this.preview.deactivate();
    this.savePreferences();
  }

  savePreferences() {
    if (!this.initialized) return;
    this.preferences.save('preprocessing', {
      sessions: [...this.selectedSessions],
      pipeline: this.pipeline.value,
      low_hz: Number(this.low.value), high_hz: Number(this.high.value),
      signals: this.plotControls.filter((control) => control.checked)
        .map((control) => control.dataset.preprocessingSignal),
      features: this.features,
      camera_visible: this.preview.cameraVisible,
      preview: this.preview.window ? {
        session_key: this.preview.window.session_key, timestamp_ns: this.preview.window.timestamp_ns,
        playhead_ns: this.preview.session ? this.preview.playheadNs : null,
      } : this.savedPreview,
    });
  }

  async apply() {
    const version = ++this.requestVersion;
    const selected = [...this.selectedKeys()];
    this.selectedSessions = new Set(selected);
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
        ...window, session_key: session.session_key, display_name: session.display_name, event_label: session.event_label,
        start_seconds: session.start_seconds, end_seconds: session.end_seconds,
      })));
      this.selectedSessions = new Set(selected);
      this.windowRange.textContent = sessions.length
        ? `${sessions[0].start_seconds} → 0 → +${sessions[0].end_seconds} S` : 'RISE · t = 0';
      this.featureDetail.textContent = sessions.length
        ? `最近 ${sessions[0].feature_window_seconds} 秒（${sessions[0].feature_window_samples} 個樣本）的滑動統計，依目前濾波結果更新；沿用所選通道顏色，單位 mV。`
        : '滑動統計依目前濾波結果更新；沿用所選通道顏色，單位 mV。';
      this.loaded = true;
      if (!this.preview.window && this.savedPreview) {
        const selectedWindow = this.windows.find((window) => (
          window.session_key === this.savedPreview.session_key && window.timestamp_ns === this.savedPreview.timestamp_ns
        ));
        if (selectedWindow) void this.preview.select(selectedWindow, {
          timestampNs: this.savedPreview.playhead_ns, autoplay: false,
        });
      }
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
      heading.textContent = this.windowTitle(window, index);
      const reviewButton = document.createElement('button');
      reviewButton.type = 'button';
      reviewButton.className = 'aligned-event-review';
      reviewButton.textContent = '在 Review 查看';
      reviewButton.setAttribute('aria-label', `在 Review 查看 ${window.session_key} 第 ${window.event_index} 次起立`);
      reviewButton.addEventListener('click', () => this.onReview(window.session_key, window.timestamp_ns));
      const fastViewButton = document.createElement('button');
      fastViewButton.type = 'button';
      fastViewButton.className = 'aligned-event-fast-view';
      fastViewButton.textContent = 'FAST VIEW';
      fastViewButton.setAttribute('aria-label', `快速查看 ${window.session_key} 第 ${window.event_index} 個 epoch`);
      fastViewButton.setAttribute('aria-pressed', String(this.preview.isSelected(window)));
      fastViewButton.addEventListener('click', () => {
        this.events.querySelectorAll('.aligned-event-fast-view').forEach((button) => {
          button.setAttribute('aria-pressed', String(button === fastViewButton));
        });
        void this.preview.select(window);
      });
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
      const deleteButton = document.createElement('button');
      deleteButton.type = 'button';
      deleteButton.className = 'aligned-event-delete danger';
      deleteButton.textContent = 'DELETE';
      deleteButton.setAttribute('aria-label', `刪除 ${window.display_name ?? window.session_key} 第 ${window.event_index} 個 label`);
      deleteButton.addEventListener('click', () => { void this.deleteEpoch(window, deleteButton); });
      actions.append(zoomLabel, fastViewButton, reviewButton, deleteButton);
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
      canvas.setAttribute('aria-label', `${window.session_key} rise ${window.event_index}: CH1–CH4, ${Object.values(FEATURE_STYLES).map(({ label }) => label).join(', ')} and hip angle from t${window.start_seconds} to t+${window.end_seconds} seconds`);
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
    this.features = this.featureControls.filter((control) => control.checked)
      .map((control) => ({
        name: control.dataset.preprocessingFeature, channel: control.dataset.preprocessingChannel,
      }));
    this.coverage = this.rangeMode.value === 'full' ? 1 : 0.98;
    this.sharedRange = this.rangeMode.value === 'fixed' ? DEFAULT_EMG_RANGE : (this.scale.checked
      ? amplitudeRange(this.windows, this.channels, this.coverage, this.features) : null);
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
      this.sharedRange || amplitudeRange([window], this.channels, this.coverage, this.features),
      this.zooms.get(canvas) || 1,
    );
    drawAlignedWaveform(canvas, window, {
      range,
      channels: this.channels, features: this.features, showAngle: this.showAngle,
    });
    const clipped = clippedSampleCount(window, this.channels, range, this.features);
    const caption = canvas.closest('.aligned-event').querySelector('p');
    caption.textContent = `t = ${window.timestamp_ns} ns · ${window.time_s.length} EXG SAMPLES`
      + (this.features.length ? ` · ${this.features.map(({ name, channel }) => `${FEATURE_STYLES[name].label} ${channel}`).join(' / ')} (mV)` : '')
      + (clipped ? ` · Y 軸外 ${clipped} 點` : '');
  }

  drawVisible() {
    for (const canvas of this.visibleCanvases) this.draw(canvas);
  }
}
