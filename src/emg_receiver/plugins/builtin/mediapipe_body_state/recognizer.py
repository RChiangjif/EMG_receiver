from __future__ import annotations

import math
from pathlib import Path

from .plugin import BodyStateObservation


STANDING_KNEE_ANGLE_DEGREES = 135.0


def body_state_from_knee_angle(knee_angle: float) -> str:
    return (
        "STANDING"
        if knee_angle >= STANDING_KNEE_ANGLE_DEGREES
        else "SITTING"
    )


def _knee_angle(hip, knee, ankle) -> float:
    upper = (hip.x - knee.x, hip.y - knee.y, hip.z - knee.z)
    lower = (ankle.x - knee.x, ankle.y - knee.y, ankle.z - knee.z)
    dot = sum(left * right for left, right in zip(upper, lower))
    magnitude = math.sqrt(sum(value * value for value in upper)) * math.sqrt(
        sum(value * value for value in lower)
    )
    cosine = min(1.0, max(-1.0, dot / magnitude))
    return math.degrees(math.acos(cosine))


def _pose_values(landmarks) -> tuple[float, ...]:
    return tuple(
        coordinate
        for landmark in landmarks
        for coordinate in (
            float(landmark.x),
            float(landmark.y),
            float(landmark.z),
            float(landmark.visibility),
            float(landmark.presence),
        )
    )


def observation_from_result(
    result,
    timestamp_ms: int,
) -> BodyStateObservation:
    if not result.pose_landmarks:
        return BodyStateObservation(timestamp_ms, 0)
    landmarks = result.pose_landmarks[0]
    world = result.pose_world_landmarks[0]
    knee_angle = sum(
        _knee_angle(world[hip], world[knee], world[ankle])
        for hip, knee, ankle in ((23, 25, 27), (24, 26, 28))
    ) / 2
    hip_angle = sum(
        _knee_angle(world[shoulder], world[hip], world[knee])
        for shoulder, hip, knee in ((11, 23, 25), (12, 24, 26))
    ) / 2
    return BodyStateObservation(
        frame_id=timestamp_ms,
        timestamp_ns=0,
        state=body_state_from_knee_angle(knee_angle),
        pose_detected=True,
        knee_angle=knee_angle,
        hip_angle=hip_angle,
        landmarks_xyz=tuple(
            coordinate
            for landmark in landmarks
            for coordinate in (float(landmark.x), float(landmark.y), float(landmark.z))
        ),
        pose_landmarks=_pose_values(landmarks),
        pose_world_landmarks=_pose_values(world),
    )


class MediaPipePoseRecognizer:
    def __init__(self, settings: dict) -> None:
        import mediapipe as mp
        from mediapipe.tasks import python
        from mediapipe.tasks.python import vision

        self._mp = mp
        model_setting = settings.get("model")
        model_path = (
            Path(model_setting).expanduser()
            if model_setting
            else Path(__file__).with_name("assets") / "pose_landmarker_lite.task"
        )
        options = vision.PoseLandmarkerOptions(
            base_options=python.BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.VIDEO,
            num_poses=1,
            min_pose_detection_confidence=float(settings.get("confidence", 0.7)),
            min_pose_presence_confidence=float(settings.get("confidence", 0.7)),
            min_tracking_confidence=float(settings.get("confidence", 0.7)),
        )
        self._recognizer = vision.PoseLandmarker.create_from_options(options)

    def process(self, bgr_frame, timestamp_ms: int) -> BodyStateObservation:
        import cv2

        rgb = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        image = self._mp.Image(image_format=self._mp.ImageFormat.SRGB, data=rgb)
        result = self._recognizer.detect_for_video(image, int(timestamp_ms))
        return observation_from_result(result, timestamp_ms)

    def close(self) -> None:
        self._recognizer.close()


def create_recognizer(settings: dict) -> MediaPipePoseRecognizer:
    return MediaPipePoseRecognizer(settings)
