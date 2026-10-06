import {
  createCategoricalTimeline,
  normalizePrediction,
} from '/static/plugin_chart.js?v=20261006-3';

const PALETTE = {
  PAPER: '#4D96FF',
  STONE: '#FF9F43',
  UNKNOWN: '#6B7280',
};

export function createVisualization({ root, plugin }) {
  const chart = createCategoricalTimeline({
    root,
    title: plugin.name,
    palette: PALETTE,
  });
  return {
    onEvent(event) {
      if (event.type === 'session.recording') {
        chart.markRecordingStart(event.payload.started_epoch_ns / 1_000_000);
        return;
      }
      if (event.type !== 'plugin.result.emg_hand_state') return;
      const payload = event.payload || {};
      chart.update(normalizePrediction({
        timestampNs: payload.timestamp_ns ?? event.timestamp_ns,
        label: payload.state,
        confidence: payload.confidence,
      }));
    },
    destroy() {
      chart.destroy();
    },
  };
}
