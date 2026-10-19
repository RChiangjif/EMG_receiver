import { createHipAngleChart } from '/static/hip_angle_chart.js?v=20261019-4';

export function createVisualization({ root, plugin }) {
  const chart = createHipAngleChart({ root, title: plugin.name });
  return {
    onEvent(event) {
      if (event.type === 'session.recording') {
        chart.markRecordingStart(event.payload.started_epoch_ns);
      } else if (event.type === 'plugin.result.mediapipe_hip_angle') {
        chart.update(event.payload);
      }
    },
    destroy() {
      chart.destroy();
    },
  };
}
