import {
  createCategoricalTimeline,
  normalizePrediction,
} from '/static/plugin_chart.js';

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
      if (event.type !== 'plugin.result.emg_hand_state') return;
      const payload = event.payload || {};
      chart.update(normalizePrediction({
        timestampNs: event.timestamp_ns,
        label: payload.state,
        confidence: payload.confidence,
      }));
    },
    destroy() {
      chart.destroy();
    },
  };
}
