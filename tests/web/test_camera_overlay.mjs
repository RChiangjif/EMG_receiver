import assert from 'node:assert/strict';
import test from 'node:test';

let overlayModule = null;
try {
  overlayModule = await import('../../src/emg_receiver/web/static/camera_overlay.js');
} catch (_error) {
  // The first TDD run intentionally reaches this branch before the module exists.
}

class FakeContext {
  constructor() {
    this.arcs = [];
    this.paths = [];
    this.fillStyle = '';
    this.strokeStyle = '';
    this.lineWidth = 1;
    this.path = [];
  }

  clearRect() {
    this.arcs = [];
    this.paths = [];
  }
  beginPath() { this.path = []; }
  moveTo(x, y) { this.path.push({ x, y }); }
  lineTo(x, y) { this.path.push({ x, y }); }
  stroke() {
    this.paths.push({ color: this.strokeStyle, points: [...this.path] });
  }
  arc(x, y, radius) { this.arcs.push({ x, y, radius, color: this.fillStyle }); }
  fill() {}
  strokeText() {}
  fillText() {}
}

function landmarkValues(count, xOffset = 0) {
  return Array.from({ length: count }, (_unused, index) => [
    xOffset + index / 100,
    index / 200,
    0,
  ]).flat();
}

test('camera overlay keeps body and hand skeletons visible together', () => {
  assert.ok(overlayModule, 'camera overlay module must exist');
  const context = new FakeContext();
  const canvas = {
    clientWidth: 400,
    clientHeight: 300,
    width: 0,
    height: 0,
    getContext: () => context,
  };
  const overlay = overlayModule.createCameraOverlay({ canvas, devicePixelRatio: 1 });

  overlay.onEvent({
    type: 'plugin.result.mediapipe_body_state',
    payload: { pose_detected: true, landmarks_xyz: landmarkValues(33) },
  });
  overlay.onEvent({
    type: 'plugin.result.mediapipe_gesture',
    payload: {
      hand_detected: true,
      gesture: 'OPEN',
      landmarks_xyz: landmarkValues(21, 0.5),
    },
  });

  assert.equal(context.arcs.length, 33 + 21);
  assert.ok(context.paths.some((path) => path.color === '#50dc50'));
  assert.ok(context.paths.some((path) => path.color === '#65a7ff'));
});

test('camera overlay clears hand and body skeletons independently', () => {
  assert.ok(overlayModule, 'camera overlay module must exist');
  const context = new FakeContext();
  const canvas = {
    clientWidth: 400,
    clientHeight: 300,
    width: 0,
    height: 0,
    getContext: () => context,
  };
  const overlay = overlayModule.createCameraOverlay({ canvas, devicePixelRatio: 1 });
  overlay.onEvent({
    type: 'plugin.result.mediapipe_body_state',
    payload: { pose_detected: true, landmarks_xyz: landmarkValues(33) },
  });
  overlay.onEvent({
    type: 'plugin.result.mediapipe_gesture',
    payload: {
      hand_detected: true,
      gesture: 'OPEN',
      landmarks_xyz: landmarkValues(21, 0.5),
    },
  });

  assert.equal(typeof overlay.clearHands, 'function');
  assert.equal(typeof overlay.clearBody, 'function');
  overlay.clearHands();
  assert.equal(context.arcs.length, 33);
  assert.ok(context.paths.some((path) => path.color === '#65a7ff'));
  assert.ok(!context.paths.some((path) => path.color === '#50dc50'));

  overlay.clearBody();
  assert.equal(context.arcs.length, 0);
  assert.equal(context.paths.length, 0);
});

test('camera overlay routes MediaPipe result events to the matching skeleton', () => {
  assert.ok(overlayModule, 'camera overlay module must exist');
  const context = new FakeContext();
  const canvas = {
    clientWidth: 400,
    clientHeight: 300,
    width: 0,
    height: 0,
    getContext: () => context,
  };
  const overlay = overlayModule.createCameraOverlay({ canvas, devicePixelRatio: 1 });

  assert.equal(typeof overlay.onEvent, 'function');
  overlay.onEvent({
    type: 'plugin.result.mediapipe_body_state',
    payload: { pose_detected: true, landmarks_xyz: landmarkValues(33) },
  });

  assert.equal(context.arcs.length, 33);
  assert.ok(context.paths.some((path) => path.color === '#65a7ff'));
});

test('camera overlay follows device pixel ratio changes between redraws', () => {
  assert.ok(overlayModule, 'camera overlay module must exist');
  const previousRatio = globalThis.devicePixelRatio;
  const context = new FakeContext();
  const canvas = {
    clientWidth: 400,
    clientHeight: 300,
    width: 0,
    height: 0,
    getContext: () => context,
  };

  try {
    globalThis.devicePixelRatio = 1;
    const overlay = overlayModule.createCameraOverlay({ canvas });
    overlay.onEvent({
      type: 'plugin.result.mediapipe_body_state',
      payload: { pose_detected: true, landmarks_xyz: landmarkValues(33) },
    });
    assert.equal(canvas.width, 400);

    globalThis.devicePixelRatio = 2;
    overlay.onEvent({
      type: 'plugin.result.mediapipe_body_state',
      payload: { pose_detected: true, landmarks_xyz: landmarkValues(33) },
    });
    assert.equal(canvas.width, 800);
  } finally {
    if (previousRatio === undefined) delete globalThis.devicePixelRatio;
    else globalThis.devicePixelRatio = previousRatio;
  }
});

test('camera overlay redraws saved pose landmark objects in review mode', () => {
  const context = new FakeContext();
  const canvas = {
    clientWidth: 400, clientHeight: 300, width: 0, height: 0,
    getContext: () => context,
  };
  const overlay = overlayModule.createCameraOverlay({ canvas, devicePixelRatio: 1 });
  overlay.setMode('review');
  overlay.setRecordedPose(Array.from({ length: 33 }, (_unused, index) => ({
    x: index / 100, y: index / 200, z: 0,
  })));

  assert.equal(context.arcs.length, 33);
  assert.ok(context.paths.some((path) => path.color === '#65a7ff'));
});

test('review overlay ignores live events until live mode is restored', () => {
  const context = new FakeContext();
  const canvas = {
    clientWidth: 400, clientHeight: 300, width: 0, height: 0,
    getContext: () => context,
  };
  const overlay = overlayModule.createCameraOverlay({ canvas, devicePixelRatio: 1 });
  overlay.setMode('review');
  overlay.setRecordedPose(Array.from({ length: 33 }, () => ({ x: 0.1, y: 0.2, z: 0 })));
  overlay.onEvent({
    type: 'plugin.result.mediapipe_body_state',
    payload: { pose_detected: true, landmarks_xyz: landmarkValues(33, 0.5) },
  });
  assert.ok(context.arcs.every((point) => point.x === 40));

  overlay.setMode('live');
  assert.ok(context.arcs.some((point) => point.x !== 40));
});
