"""MediaPipe gesture recognition, callback state, and landmark drawing."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from pathlib import Path

import cv2
import mediapipe as mp
from mediapipe.tasks import python
from mediapipe.tasks.python import vision
from mediapipe.tasks.python.components import processors


# MediaPipe inference settings
MIN_HAND_DETECTION_CONFIDENCE = 0.5
MIN_HAND_PRESENCE_CONFIDENCE = 0.5
MIN_TRACKING_CONFIDENCE = 0.5
GESTURE_CATEGORY_ALLOWLIST = ("Closed_Fist", "Open_Palm")
GESTURE_LABELS = {
    "Open_Palm": "OPEN",
    "Closed_Fist": "FIST",
}
INFERENCE_FPS_WINDOW_SECONDS = 1.0

# Hand overlay settings (OpenCV uses BGR colors)
CONNECTION_COLOR = (80, 220, 80)
CONNECTION_THICKNESS = 3
LANDMARK_FILL_COLOR = (30, 30, 255)
LANDMARK_OUTLINE_COLOR = (255, 255, 255)
LANDMARK_RADIUS = 5
LANDMARK_OUTLINE_RADIUS = 7
LANDMARK_OUTLINE_THICKNESS = 1
LABEL_FONT = cv2.FONT_HERSHEY_SIMPLEX
LABEL_FONT_SCALE = 0.7
LABEL_THICKNESS = 2
LABEL_VERTICAL_MARGIN = 12
LABEL_MINIMUM_Y = 25
GESTURE_COLORS = {
    "OPEN": (0, 255, 0),
    "FIST": (0, 80, 255),
    "OTHER": (0, 255, 255),
}

CONNECTIONS = tuple(
    (connection.start, connection.end)
    for connection in vision.HandLandmarksConnections.HAND_CONNECTIONS
)


@dataclass(frozen=True)
class RecognitionStats:
    inference_fps: float = 0.0
    hand_count: int = 0


@dataclass(frozen=True)
class HandObservation:
    """One MediaPipe result tied to the camera frame submitted at ``time_s``."""

    time_s: float
    gesture: str = "OTHER"
    gesture_score: float | None = None
    hand_detected: bool = False
    hand_x: float | None = None
    hand_y: float | None = None
    handedness: str | None = None
    handedness_score: float | None = None
    # Flattened landmark_0_x, landmark_0_y, landmark_0_z, ... landmark_20_z.
    # Keeping these in the raw capture makes it possible to revise ground-truth
    # rules later without recording the participant again.
    landmarks_xyz: tuple[float, ...] = ()


class _LiveResultStore:
    """Pass MediaPipe callback results safely to the OpenCV display thread."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._result: vision.GestureRecognizerResult | None = None
        self._inference_fps = 0.0
        self._completion_times: deque[float] = deque()
        self._observations: list[HandObservation] = []

    def update(
        self,
        result: vision.GestureRecognizerResult,
        _output_image: mp.Image,
        timestamp_ms: int,
    ) -> None:
        now = time.perf_counter()
        observation = _first_hand_observation(result, timestamp_ms / 1000.0)
        with self._lock:
            self._completion_times.append(now)
            cutoff = now - INFERENCE_FPS_WINDOW_SECONDS
            while (
                len(self._completion_times) > 2
                and self._completion_times[1] < cutoff
            ):
                self._completion_times.popleft()

            if len(self._completion_times) >= 2:
                elapsed = self._completion_times[-1] - self._completion_times[0]
                self._inference_fps = (
                    len(self._completion_times) - 1
                ) / max(elapsed, 1e-6)
            self._result = result
            self._observations.append(observation)

    def snapshot(self) -> tuple[vision.GestureRecognizerResult | None, float]:
        with self._lock:
            return self._result, self._inference_fps

    def observations(self) -> list[HandObservation]:
        with self._lock:
            return list(self._observations)


class MediaPipeGestureRecognizer:
    """Own a LIVE_STREAM recognizer and accept OpenCV BGR input frames."""

    def __init__(
        self,
        model_path: Path,
        max_hands: int,
        gesture_confidence: float,
    ) -> None:
        self._results = _LiveResultStore()
        self._started_at_ns: int | None = None
        self._last_timestamp_ms = -1

        options = vision.GestureRecognizerOptions(
            base_options=python.BaseOptions(model_asset_path=str(model_path)),
            running_mode=vision.RunningMode.LIVE_STREAM,
            num_hands=max_hands,
            min_hand_detection_confidence=MIN_HAND_DETECTION_CONFIDENCE,
            min_hand_presence_confidence=MIN_HAND_PRESENCE_CONFIDENCE,
            min_tracking_confidence=MIN_TRACKING_CONFIDENCE,
            canned_gesture_classifier_options=processors.ClassifierOptions(
                score_threshold=gesture_confidence,
                category_allowlist=list(GESTURE_CATEGORY_ALLOWLIST),
            ),
            result_callback=self._results.update,
        )
        self._recognizer = vision.GestureRecognizer.create_from_options(options)

    def submit(self, bgr_frame) -> float:
        """Send a frame to MediaPipe and return its relative capture time."""
        rgb_frame = cv2.cvtColor(bgr_frame, cv2.COLOR_BGR2RGB)
        image = mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb_frame)
        now_ns = time.perf_counter_ns()
        if self._started_at_ns is None:
            self._started_at_ns = now_ns
        timestamp_ms = max(
            self._last_timestamp_ms + 1,
            (now_ns - self._started_at_ns) // 1_000_000,
        )
        self._last_timestamp_ms = timestamp_ms

        # LIVE_STREAM may drop input frames when busy. It does not block the
        # camera/display loop or accumulate an increasingly stale frame queue.
        self._recognizer.recognize_async(image, timestamp_ms)
        return timestamp_ms / 1000.0

    @property
    def started_perf_ns(self) -> int | None:
        """Host monotonic timestamp used as MediaPipe time zero."""
        return self._started_at_ns

    def draw_latest(self, frame) -> RecognitionStats:
        """Draw the newest completed result and return its current statistics."""
        result, inference_fps = self._results.snapshot()
        if result is None:
            return RecognitionStats(inference_fps=inference_fps)

        _draw_hands(frame, result)
        return RecognitionStats(
            inference_fps=inference_fps,
            hand_count=len(result.hand_landmarks),
        )

    def close(self) -> None:
        self._recognizer.close()

    def observations(self) -> list[HandObservation]:
        """Return all completed results in submitted-frame timestamp order."""
        return self._results.observations()

    def __enter__(self) -> MediaPipeGestureRecognizer:
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        self.close()


def _draw_hands(frame, result: vision.GestureRecognizerResult) -> None:
    height, width = frame.shape[:2]

    for hand_index, landmarks in enumerate(result.hand_landmarks):
        points = [
            (
                min(width - 1, max(0, int(landmark.x * width))),
                min(height - 1, max(0, int(landmark.y * height))),
            )
            for landmark in landmarks
        ]

        for start, end in CONNECTIONS:
            cv2.line(
                frame,
                points[start],
                points[end],
                CONNECTION_COLOR,
                CONNECTION_THICKNESS,
            )

        for point in points:
            cv2.circle(frame, point, LANDMARK_RADIUS, LANDMARK_FILL_COLOR, -1)
            cv2.circle(
                frame,
                point,
                LANDMARK_OUTLINE_RADIUS,
                LANDMARK_OUTLINE_COLOR,
                LANDMARK_OUTLINE_THICKNESS,
            )

        gesture = "OTHER"
        gesture_score = None
        if hand_index < len(result.gestures) and result.gestures[hand_index]:
            category = result.gestures[hand_index][0]
            gesture = GESTURE_LABELS.get(category.category_name, "OTHER")
            gesture_score = category.score

        label = "Hand"
        if hand_index < len(result.handedness) and result.handedness[hand_index]:
            category = result.handedness[hand_index][0]
            label = category.category_name or label
            if category.score is not None:
                label += f" {category.score:.0%}"
        label += f" | {gesture}"
        if gesture_score is not None:
            label += f" {gesture_score:.0%}"

        label_color = GESTURE_COLORS[gesture]
        x = min(point[0] for point in points)
        y = max(
            LABEL_MINIMUM_Y,
            min(point[1] for point in points) - LABEL_VERTICAL_MARGIN,
        )
        cv2.putText(
            frame,
            label,
            (x, y),
            LABEL_FONT,
            LABEL_FONT_SCALE,
            label_color,
            LABEL_THICKNESS,
            cv2.LINE_AA,
        )


def _first_hand_observation(
    result: vision.GestureRecognizerResult,
    time_s: float,
) -> HandObservation:
    """Reduce a result to the first hand, which is the recording default."""
    if not result.hand_landmarks:
        return HandObservation(time_s=time_s)

    landmarks = result.hand_landmarks[0]
    # Wrist plus the four metacarpophalangeal joints give a stable palm centre
    # whose position changes less with finger articulation than all 21 points.
    palm_landmark_indices = (0, 5, 9, 13, 17)
    hand_x = sum(landmarks[index].x for index in palm_landmark_indices) / len(
        palm_landmark_indices
    )
    hand_y = sum(landmarks[index].y for index in palm_landmark_indices) / len(
        palm_landmark_indices
    )

    gesture = "OTHER"
    gesture_score = None
    if result.gestures and result.gestures[0]:
        category = result.gestures[0][0]
        gesture = GESTURE_LABELS.get(category.category_name, "OTHER")
        gesture_score = category.score

    handedness = None
    handedness_score = None
    if result.handedness and result.handedness[0]:
        category = result.handedness[0][0]
        handedness = category.category_name or None
        handedness_score = category.score

    return HandObservation(
        time_s=time_s,
        gesture=gesture,
        gesture_score=gesture_score,
        hand_detected=True,
        hand_x=min(1.0, max(0.0, hand_x)),
        hand_y=min(1.0, max(0.0, hand_y)),
        handedness=handedness,
        handedness_score=handedness_score,
        landmarks_xyz=tuple(
            coordinate
            for landmark in landmarks
            for coordinate in (float(landmark.x), float(landmark.y), float(landmark.z))
        ),
    )
