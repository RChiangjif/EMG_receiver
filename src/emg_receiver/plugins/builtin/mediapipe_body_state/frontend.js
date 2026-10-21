import {
  createCategoricalTimeline,
  normalizePrediction,
} from '/static/plugin_chart.js';

const PALETTE = {
  SITTING: '#4D6BFF',
  BEND_KNEE: '#4D6BFF',
  STANDING: '#FF6B4A',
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
      if (event.type !== 'plugin.result.mediapipe_body_state') return;
      const payload = event.payload || {};
      chart.update(normalizePrediction({
        timestampNs: payload.timestamp_ns ?? event.timestamp_ns,
        label: payload.pose_detected ? payload.state : 'UNKNOWN',
        confidence: null,
      }));
    },
    destroy() {
      chart.destroy();
    },
  };
}
