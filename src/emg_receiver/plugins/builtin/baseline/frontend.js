import { createBaselineChart } from '/static/baseline_chart.js';

export function createVisualization({ root, plugin }) {
  const chart = createBaselineChart({
    root,
    title: `${plugin.name} · 4–40 Hz · 0.1 s RMS`,
  });
  return {
    onEvent(event) {
      if (event.type === 'session.recording') {
        chart.markRecordingStart(event.payload.started_epoch_ns);
        return;
      }
      if (event.type !== 'plugin.result.baseline') return;
      const payload = event.payload || {};
      chart.update({ ...payload, timestamp_ns: payload.timestamp_ns ?? event.timestamp_ns });
    },
    destroy() {
      chart.destroy();
    },
  };
}
