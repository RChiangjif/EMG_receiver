import assert from 'node:assert/strict';
import test from 'node:test';

let cameraViewModule = null;
try {
  cameraViewModule = await import('../../src/emg_receiver/web/static/review_camera_view.js');
} catch (_error) {
  // The first TDD run reaches this branch before the module is added.
}

test('review camera module toggles video visibility without changing playback', () => {
  assert.ok(cameraViewModule, 'review camera view module must exist');
  const classes = new Set(['review-mode']);
  const body = {
    classList: {
      toggle(name, enabled) {
        if (enabled) classes.add(name);
        else classes.delete(name);
      },
    },
  };
  const attributes = new Map();
  const button = {
    textContent: '',
    setAttribute(name, value) { attributes.set(name, value); },
  };
  const controller = cameraViewModule.createReviewCameraView({ body, button });

  assert.equal(classes.has('review-camera-video-visible'), false);
  assert.equal(button.textContent, 'SHOW VIDEO');
  assert.equal(attributes.get('aria-pressed'), 'false');

  controller.toggle();
  assert.equal(classes.has('review-camera-video-visible'), true);
  assert.equal(button.textContent, 'HIDE VIDEO');
  assert.equal(attributes.get('aria-pressed'), 'true');

  controller.toggle();
  assert.equal(classes.has('review-camera-video-visible'), false);
  assert.equal(button.textContent, 'SHOW VIDEO');
});
