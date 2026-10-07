from __future__ import annotations

from pathlib import Path

from .plugin import GestureObservation, HandObservation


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
            min_hand_detection_confidence=0.5,
            min_hand_presence_confidence=0.5,
            min_tracking_confidence=0.5,
            canned_gesture_classifier_options=processors.ClassifierOptions(
                score_threshold=float(settings.get("confidence", 0.5)),
                category_allowlist=["Closed_Fist", "Open_Palm"],
            ),
        )
        self._recognizer = vision.GestureRecognizer.create_from_options(options)

    def process(self, bgr_frame, timestamp_ms: int) -> GestureObservation:
        import cv2

        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self._recognizer.recognize_for_video(image, int(timestamp_ms))
        return observation_from_result(result, timestamp_ms)

    def close(self) -> None:
        self._recognizer.close()


def observation_from_result(result, timestamp_ms: int) -> GestureObservation:
    if not result.hand_landmarks:
        return GestureObservation(timestamp_ms, 0)
    hands = tuple(
        _hand_observation(result, index)
        for index in range(len(result.hand_landmarks))
    )
    first = hands[0]
    return GestureObservation(
        frame_id=timestamp_ms,
        timestamp_ns=0,
        gesture=first.gesture,
        confidence=first.confidence,
        hand_detected=True,
        handedness=first.handedness,
        handedness_score=first.handedness_score,
        hand_x=first.hand_x,
        hand_y=first.hand_y,
        landmarks_xyz=first.landmarks_xyz,
        hands=hands,
    )


def _hand_observation(result, hand_index: int) -> HandObservation:
    landmarks = result.hand_landmarks[hand_index]
    palm_indices = (0, 5, 9, 13, 17)
    gesture = "OTHER"
    confidence = None
    if len(result.gestures) > hand_index and result.gestures[hand_index]:
        category = result.gestures[hand_index][0]
        gesture = {"Open_Palm": "OPEN", "Closed_Fist": "FIST"}.get(
            category.category_name,
            "OTHER",
        )
        confidence = float(category.score)
    handedness = None
    if len(result.handedness) > hand_index and result.handedness[hand_index]:
        category = result.handedness[hand_index][0]
        handedness = category.category_name or None
        handedness_score = float(category.score) if category.score is not None else None
    else:
        handedness_score = None
    center_x = sum(landmarks[index].x for index in palm_indices) / len(palm_indices)
    center_y = sum(landmarks[index].y for index in palm_indices) / len(palm_indices)
    flattened = tuple(
        value
        for point in landmarks
        for value in (float(point.x), float(point.y), float(point.z))
    )
    return HandObservation(
        gesture=gesture,
        confidence=confidence,
        hand_detected=True,
        handedness=handedness,
        handedness_score=handedness_score,
        hand_x=min(1.0, max(0.0, center_x)),
        hand_y=min(1.0, max(0.0, center_y)),
        landmarks_xyz=flattened,
    )


def create_recognizer(settings: dict) -> MediaPipeRecognizer:
    return MediaPipeRecognizer(settings)
