export function createReviewCameraView({ body, button, visible: initialVisible = false }) {
  let visible = initialVisible;

  function render() {
    body.classList.toggle('review-camera-video-visible', visible);
    button.textContent = visible ? 'HIDE VIDEO' : 'SHOW VIDEO';
    button.setAttribute('aria-pressed', String(visible));
  }

  render();
  return {
    get visible() { return visible; },
    toggle() {
      visible = !visible;
      render();
    },
  };
}
