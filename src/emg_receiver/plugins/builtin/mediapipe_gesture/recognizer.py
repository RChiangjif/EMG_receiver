from __future__ import annotations

from pathlib import Path

from .plugin import GestureObservation


class MediaPipeRecognizer:
    def __init__(self, settings: dict) -> None:
        import mediapipe as mp
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision
        from mediapipe.tasks.python.components import processors

        self._mp = mp
        self._vision = vision
        model_setting = settings.get("model")
        model_path = (
            Path(model_setting).expanduser()
            if model_setting
            else Path(__file__).with_name("assets") / "gesture_recognizer.task"
        )
        options = vision.GestureRecognizerOptions(
            base_options=python.BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.VIDEO,
            num_hands=int(settings.get("max_hands", 1)),
            canned_gesture_classifier_options=processors.ClassifierOptions(
                score_threshold=float(settings.get("confidence", 0.6)),
                category_allowlist=["Closed_Fist", "Open_Palm"],
            ),
        )
        self._recognizer = vision.GestureRecognizer.create_from_options(options)

    def process(self, bgr_frame, timestamp_ms: int) -> GestureObservation:
        import cv2

        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self._recognizer.recognize_for_video(image, int(timestamp_ms))
        if not result.hand_landmarks:
            return GestureObservation(timestamp_ms, 0)
        landmarks = result.hand_landmarks[0]
        gesture = "OTHER"
        confidence = None
        if result.gestures and result.gestures[0]:
            category = result.gestures[0][0]
            gesture = {"Open_Palm": "OPEN", "Closed_Fist": "FIST"}.get(
                category.category_name,
                "OTHER",
            )
            confidence = float(category.score)
        handedness = None
        if result.handedness and result.handedness[0]:
            handedness = result.handedness[0][0].category_name
        center_x = sum(point.x for point in landmarks) / len(landmarks)
        center_y = sum(point.y for point in landmarks) / len(landmarks)
        flattened = tuple(
            value
            for point in landmarks
            for value in (float(point.x), float(point.y), float(point.z))
        )
        return GestureObservation(
            frame_id=timestamp_ms,
            timestamp_ns=0,
            gesture=gesture,
            confidence=confidence,
            handedness=handedness,
            hand_x=center_x,
            hand_y=center_y,
            landmarks_xyz=flattened,
        )

    def close(self) -> None:
        self._recognizer.close()


def create_recognizer(settings: dict) -> MediaPipeRecognizer:
    return MediaPipeRecognizer(settings)
