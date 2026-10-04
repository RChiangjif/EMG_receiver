import {
  createCategoricalTimeline,
  normalizePrediction,
} from '/static/plugin_chart.js';

export function createVisualization({ root, plugin }) {
  const chart = createCategoricalTimeline({
    root,
    title: plugin.name,
    palette: { UNKNOWN: '#6B7280' },
  });
  return {
    onEvent(event) {
      if (event.type !== 'plugin.result.mediapipe_gesture') return;
      const payload = event.payload || {};
      chart.update(normalizePrediction({
        timestampNs: event.timestamp_ns,
        label: payload.hand_detected ? payload.gesture : 'UNKNOWN',
        confidence: payload.confidence,
      }));
    },
    destroy() {
      chart.destroy();
    },
  };
}
