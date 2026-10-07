export function createReviewCameraView({ body, button }) {
  let visible = false;

  function render() {
    body.classList.toggle('review-camera-video-visible', visible);
    button.textContent = visible ? 'HIDE VIDEO' : 'SHOW VIDEO';
    button.setAttribute('aria-pressed', String(visible));
  }

  render();
  return {
    toggle() {
      visible = !visible;
      render();
    },
  };
}
