const HAND_CONNECTIONS = [
  [0, 1], [1, 2], [2, 3], [3, 4],
  [0, 5], [5, 6], [6, 7], [7, 8],
  [5, 9], [9, 10], [10, 11], [11, 12],
  [9, 13], [13, 14], [14, 15], [15, 16],
  [13, 17], [17, 18], [18, 19], [19, 20], [0, 17],
];

const BODY_CONNECTIONS = [
  [0, 1], [1, 2], [2, 3], [3, 7],
  [0, 4], [4, 5], [5, 6], [6, 8], [9, 10],
  [11, 12], [11, 13], [13, 15], [15, 17], [15, 19], [15, 21], [17, 19],
  [12, 14], [14, 16], [16, 18], [16, 20], [16, 22], [18, 20],
  [11, 23], [12, 24], [23, 24],
  [23, 25], [25, 27], [27, 29], [29, 31], [27, 31],
  [24, 26], [26, 28], [28, 30], [30, 32], [28, 32],
];

function pointsFromLandmarks(landmarks, count, width, height) {
  const points = [];
  for (let index = 0; index < count; index += 1) {
    points.push({
      x: landmarks[index * 3] * width,
      y: landmarks[index * 3 + 1] * height,
    });
  }
  return points;
}

function drawConnections(context, points, connections, color, lineWidth) {
  context.strokeStyle = color;
  context.lineWidth = lineWidth;
  connections.forEach(([start, end]) => {
    context.beginPath();
    context.moveTo(points[start].x, points[start].y);
    context.lineTo(points[end].x, points[end].y);
    context.stroke();
  });
}

function drawPoints(context, points, ratio, fillStyle) {
  points.forEach((point) => {
    context.beginPath();
    context.arc(point.x, point.y, 4 * ratio, 0, Math.PI * 2);
    context.fillStyle = fillStyle;
    context.fill();
    context.strokeStyle = '#ffffff';
    context.lineWidth = ratio;
    context.stroke();
  });
}

export function createCameraOverlay({
  canvas,
  devicePixelRatio = null,
}) {
  let mode = 'live';
  let liveBodyObservation = null;
  let liveHandObservation = null;
  let recordedBodyObservation = null;

  function drawBody(context, width, height, ratio) {
    const bodyObservation = mode === 'review' ? recordedBodyObservation : liveBodyObservation;
    if (!bodyObservation?.pose_detected || bodyObservation.landmarks_xyz?.length < 99) return;
    const points = pointsFromLandmarks(bodyObservation.landmarks_xyz, 33, width, height);
    drawConnections(context, points, BODY_CONNECTIONS, '#65a7ff', 3 * ratio);
    drawPoints(context, points, ratio, '#ffc857');
  }

  function drawHands(context, width, height, ratio) {
    const handObservation = mode === 'review' ? null : liveHandObservation;
    const hands = handObservation?.hands?.length
      ? handObservation.hands
      : (handObservation?.hand_detected ? [handObservation] : []);
    hands.forEach((hand) => {
      if (hand.landmarks_xyz?.length < 63) return;
      const points = pointsFromLandmarks(hand.landmarks_xyz, 21, width, height);
      drawConnections(context, points, HAND_CONNECTIONS, '#50dc50', 3 * ratio);
      drawPoints(context, points, ratio, '#ff3333');

      const confidence = hand.confidence == null
        ? ''
        : ` ${Math.round(hand.confidence * 100)}%`;
      const handedness = hand.handedness || 'Hand';
      const label = `${handedness} | ${hand.gesture}${confidence}`;
      const labelX = Math.min(...points.map((point) => point.x));
      const labelY = Math.max(
        20 * ratio,
        Math.min(...points.map((point) => point.y)) - 10 * ratio,
      );
      context.font = `700 ${21 * ratio}px ui-monospace, monospace`;
      context.lineWidth = 3 * ratio;
      context.strokeStyle = '#050607';
      context.strokeText(label, labelX, labelY);
      context.fillStyle = hand.gesture === 'FIST' ? '#ff5050' : '#52d4a2';
      context.fillText(label, labelX, labelY);
    });
  }

  function redraw() {
    const ratio = devicePixelRatio ?? (globalThis.devicePixelRatio || 1);
    const width = Math.max(1, Math.floor(canvas.clientWidth * ratio));
    const height = Math.max(1, Math.floor(canvas.clientHeight * ratio));
    if (canvas.width !== width || canvas.height !== height) {
      canvas.width = width;
      canvas.height = height;
    }
    const context = canvas.getContext('2d');
    context.clearRect(0, 0, width, height);
    drawBody(context, width, height, ratio);
    drawHands(context, width, height, ratio);
  }

  return {
    setMode(nextMode) {
      mode = nextMode === 'review' ? 'review' : 'live';
      redraw();
    },
    setRecordedPose(landmarks) {
      const values = Array.isArray(landmarks)
        ? landmarks.flatMap((landmark) => [landmark.x, landmark.y, landmark.z])
        : [];
      recordedBodyObservation = {
        pose_detected: values.length >= 99,
        landmarks_xyz: values,
      };
      redraw();
    },
    clearBody() {
      if (mode === 'review') recordedBodyObservation = null;
      else liveBodyObservation = null;
      redraw();
    },
    clearHands() {
      liveHandObservation = null;
      redraw();
    },
    onEvent(event) {
      if (event.type === 'plugin.result.mediapipe_body_state') {
        liveBodyObservation = event.payload;
        if (mode === 'live') redraw();
      } else if (event.type === 'plugin.result.mediapipe_gesture') {
        liveHandObservation = event.payload;
        if (mode === 'live') redraw();
      }
    },
  };
}
