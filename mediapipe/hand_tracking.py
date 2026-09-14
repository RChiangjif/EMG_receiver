"""Real-time hand gesture recognition with MediaPipe and OpenCV."""

from __future__ import annotations

import argparse
import bisect
import csv
import math
import sys
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

import cv2

from mediapipe_recognizer import HandObservation, MediaPipeGestureRecognizer


ROOT = Path(__file__).resolve().parent

# ---------------------------------------------------------------------------
# Application settings
# Change these values here, or override the user-facing ones with CLI options.
# Webcam C170 accepts at most 30 FPS; requesting 40/60 is clamped back to 30.
# ---------------------------------------------------------------------------
CAMERA_DEVICE = "0"
CAMERA_WIDTH = 640
CAMERA_HEIGHT = 480
CAMERA_FPS = 30
CAMERA_FOURCC = "MJPG"
CAMERA_BUFFER_SIZE = 2
MINIMUM_DISPLAY_FPS = 20.0

MODEL_PATH = ROOT / "models" / "gesture_recognizer.task"
MAX_HANDS = 1
GESTURE_CONFIDENCE = 0.5
MIRROR_IMAGE = False

CSV_RECORDING_FPS = 20.0
DEFAULT_DATA_DIRECTORY = ROOT / "data"

FPS_MEASUREMENT_WINDOW_SECONDS = 1.0
WINDOW_NAME = "MediaPipe Gesture Recognizer - Q/Esc to quit"
QUIT_KEYS = (ord("q"), 27)

HUD_FONT = cv2.FONT_HERSHEY_SIMPLEX
HUD_FONT_SCALE = 0.7
HUD_THICKNESS = 2
HUD_FPS_POSITION = (10, 30)
HUD_HANDS_POSITION = (10, 58)
HUD_OK_COLOR = (0, 255, 0)
HUD_WARNING_COLOR = (0, 80, 255)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Use a webcam to recognize open palms and closed fists."
    )
    parser.add_argument(
        "--camera",
        default=CAMERA_DEVICE,
        help=f"Camera index or device path (default: {CAMERA_DEVICE}).",
    )
    parser.add_argument(
        "--model",
        type=Path,
        default=MODEL_PATH,
        help=f"MediaPipe gesture recognizer model (default: {MODEL_PATH}).",
    )
    parser.add_argument("--width", type=int, default=CAMERA_WIDTH)
    parser.add_argument("--height", type=int, default=CAMERA_HEIGHT)
    parser.add_argument("--fps", type=int, default=CAMERA_FPS)
    parser.add_argument(
        "--min-fps",
        type=float,
        default=MINIMUM_DISPLAY_FPS,
        help=(
            "Highlight display FPS below this target "
            f"(default: {MINIMUM_DISPLAY_FPS:g})."
        ),
    )
    parser.add_argument("--max-hands", type=int, default=MAX_HANDS)
    parser.add_argument(
        "--csv-output",
        type=Path,
        help=(
            "Gesture CSV path. The default is a timestamped file under "
            f"{DEFAULT_DATA_DIRECTORY}."
        ),
    )
    parser.add_argument(
        "--gesture-confidence",
        type=float,
        default=GESTURE_CONFIDENCE,
        help=(
            "Minimum OPEN/FIST confidence "
            f"(default: {GESTURE_CONFIDENCE:g})."
        ),
    )
    mirror_group = parser.add_mutually_exclusive_group()
    mirror_group.add_argument(
        "--mirror",
        action="store_true",
        help="Horizontally mirror the webcam image.",
    )
    mirror_group.add_argument(
        "--no-mirror",
        dest="mirror",
        action="store_false",
        help=argparse.SUPPRESS,
    )
    parser.set_defaults(mirror=MIRROR_IMAGE)
    return parser.parse_args()


def camera_source(value: str) -> int | str:
    return int(value) if value.isdigit() else value


def open_camera(args: argparse.Namespace) -> cv2.VideoCapture:
    source = camera_source(args.camera)
    cap = cv2.VideoCapture(source, cv2.CAP_V4L2)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(source)

    if not cap.isOpened():
        raise RuntimeError(
            f"Cannot open camera {args.camera!r}. "
            "Check that /dev/video0 exists and that no other app is using it."
        )

    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*CAMERA_FOURCC))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_FPS, args.fps)
    # Webcam C170 over WSL/USBIP needs at least two V4L2 buffers to sustain its
    # frame rate. One buffer halves measured throughput; two keeps latency lower
    # than the four-buffer backend default while retaining about 25 FPS.
    cap.set(cv2.CAP_PROP_BUFFERSIZE, CAMERA_BUFFER_SIZE)
    return cap


def fourcc_name(value: float) -> str:
    """Convert OpenCV's numeric FOURCC value to a readable string."""
    number = int(value)
    return "".join(chr((number >> (8 * index)) & 0xFF) for index in range(4))


def print_camera_configuration(cap: cv2.VideoCapture, target_fps: float) -> None:
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    fps = cap.get(cv2.CAP_PROP_FPS)
    codec = fourcc_name(cap.get(cv2.CAP_PROP_FOURCC)).strip("\x00") or "unknown"
    print(f"Camera: {width}x{height} @ {fps:.1f} FPS, FOURCC={codec}")
    if 0 < fps < target_fps:
        print(
            f"Warning: camera negotiated {fps:.1f} FPS, below the "
            f"{target_fps:.1f} FPS target.",
            file=sys.stderr,
        )


class FpsMeter:
    """Rolling FPS measurement that is less noisy than a one-frame sample."""

    def __init__(
        self,
        window_seconds: float = FPS_MEASUREMENT_WINDOW_SECONDS,
    ) -> None:
        self.window_seconds = window_seconds
        self._timestamps: deque[float] = deque()

    def tick(self, timestamp: float | None = None) -> float:
        now = time.perf_counter() if timestamp is None else timestamp
        self._timestamps.append(now)
        cutoff = now - self.window_seconds
        while len(self._timestamps) > 2 and self._timestamps[1] < cutoff:
            self._timestamps.popleft()
        if len(self._timestamps) < 2:
            return 0.0
        elapsed = self._timestamps[-1] - self._timestamps[0]
        return (len(self._timestamps) - 1) / max(elapsed, 1e-6)


def window_is_visible(window_name: str) -> bool:
    """Return False instead of raising when the user closes the Qt window."""
    try:
        return cv2.getWindowProperty(window_name, cv2.WND_PROP_VISIBLE) >= 1
    except cv2.error:
        return False


def validate_args(args: argparse.Namespace) -> str | None:
    if args.width <= 0 or args.height <= 0:
        return "--width and --height must be greater than zero."
    if args.fps <= 0 or args.min_fps <= 0:
        return "--fps and --min-fps must be greater than zero."
    if args.max_hands <= 0:
        return "--max-hands must be greater than zero."
    if not 0.0 <= args.gesture_confidence <= 1.0:
        return "--gesture-confidence must be between 0 and 1."
    return None


def automatic_csv_path(now: datetime | None = None) -> Path:
    """Choose a timestamped output name without overwriting a prior capture."""
    now = now or datetime.now()
    stem = f"camera_{now:%Y%m%d_%H%M%S}"
    candidate = DEFAULT_DATA_DIRECTORY / f"{stem}.csv"
    suffix = 2
    while candidate.exists():
        candidate = DEFAULT_DATA_DIRECTORY / f"{stem}_{suffix}.csv"
        suffix += 1
    return candidate


def resolve_csv_path(value: Path | None) -> Path:
    if value is None:
        return automatic_csv_path()
    path = value.expanduser()
    return path if path.suffix.lower() == ".csv" else path.with_suffix(".csv")


def _nearest_observation(
    observations: list[HandObservation],
    observation_times: list[float],
    target_time_s: float,
) -> HandObservation | None:
    """Return the completed result whose source frame is nearest the 20 Hz slot."""
    if not observations:
        return None

    right = bisect.bisect_left(observation_times, target_time_s)
    if right == 0:
        return observations[0]
    if right == len(observations):
        return observations[-1]

    before = observations[right - 1]
    after = observations[right]
    if target_time_s - before.time_s <= after.time_s - target_time_s:
        return before
    return after


def _csv_float(value: float | None) -> str:
    return "" if value is None else f"{value:.6f}"


def write_camera_csv(
    output_path: Path,
    observations: list[HandObservation],
    duration_s: float,
    recording_started_at: datetime,
    recording_fps: float = CSV_RECORDING_FPS,
) -> int:
    """Resample recognition results onto a fixed-rate timeline and save them."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    observations = sorted(observations, key=lambda observation: observation.time_s)
    observation_times = [observation.time_s for observation in observations]
    final_frame_index = max(0, math.floor(max(0.0, duration_s) * recording_fps))

    with output_path.open("x", newline="", encoding="utf-8") as output_file:
        writer = csv.writer(output_file)
        writer.writerow([
            "frame_index",
            "time_s",
            "timestamp_iso",
            "source_frame_time_s",
            "gesture",
            "gesture_score",
            "hand_detected",
            "hand_x",
            "hand_y",
            "handedness",
            "handedness_score",
        ])

        for frame_index in range(final_frame_index + 1):
            target_time_s = frame_index / recording_fps
            observation = _nearest_observation(
                observations,
                observation_times,
                target_time_s,
            )
            wall_time = recording_started_at + timedelta(seconds=target_time_s)

            if observation is None:
                observation = HandObservation(time_s=target_time_s)
                source_frame_time = ""
            else:
                source_frame_time = f"{observation.time_s:.6f}"

            writer.writerow([
                frame_index,
                f"{target_time_s:.6f}",
                wall_time.isoformat(timespec="milliseconds"),
                source_frame_time,
                observation.gesture,
                _csv_float(observation.gesture_score),
                int(observation.hand_detected),
                _csv_float(observation.hand_x),
                _csv_float(observation.hand_y),
                observation.handedness or "",
                _csv_float(observation.handedness_score),
            ])

    return final_frame_index + 1


def draw_status(
    frame,
    display_fps: float,
    inference_fps: float,
    hand_count: int,
    minimum_fps: float,
) -> None:
    fps_color = (
        HUD_OK_COLOR
        if display_fps == 0 or display_fps >= minimum_fps
        else HUD_WARNING_COLOR
    )
    cv2.putText(
        frame,
        f"View: {display_fps:.1f} FPS  MP: {inference_fps:.1f} FPS",
        HUD_FPS_POSITION,
        HUD_FONT,
        HUD_FONT_SCALE,
        fps_color,
        HUD_THICKNESS,
        cv2.LINE_AA,
    )
    cv2.putText(
        frame,
        f"Hands: {hand_count}",
        HUD_HANDS_POSITION,
        HUD_FONT,
        HUD_FONT_SCALE,
        HUD_OK_COLOR,
        HUD_THICKNESS,
        cv2.LINE_AA,
    )


def main() -> int:
    args = parse_args()
    validation_error = validate_args(args)
    if validation_error:
        print(validation_error, file=sys.stderr)
        return 2
    model_path = args.model.expanduser().resolve()
    if not model_path.is_file():
        print(
            f"Model not found: {model_path}\n"
            "Download gesture_recognizer.task into the models directory first.",
            file=sys.stderr,
        )
        return 2

    csv_path = resolve_csv_path(args.csv_output)
    if csv_path.exists():
        print(f"CSV output already exists: {csv_path}", file=sys.stderr)
        return 2

    try:
        cap = open_camera(args)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1

    print_camera_configuration(cap, args.min_fps)

    display_fps_meter = FpsMeter()
    recognizer = None
    recording_started_at = None
    last_frame_time_s = None

    try:
        try:
            recognizer = MediaPipeGestureRecognizer(
                model_path=model_path,
                max_hands=args.max_hands,
                gesture_confidence=args.gesture_confidence,
            )
            with recognizer:
                while cap.isOpened():
                    ok, frame = cap.read()
                    if not ok:
                        print("Camera stopped returning frames.", file=sys.stderr)
                        break

                    if args.mirror:
                        frame = cv2.flip(frame, 1)

                    if recording_started_at is None:
                        recording_started_at = datetime.now().astimezone()
                    last_frame_time_s = recognizer.submit(frame)
                    stats = recognizer.draw_latest(frame)

                    display_fps = display_fps_meter.tick()
                    draw_status(
                        frame,
                        display_fps=display_fps,
                        inference_fps=stats.inference_fps,
                        hand_count=stats.hand_count,
                        minimum_fps=args.min_fps,
                    )

                    cv2.imshow(WINDOW_NAME, frame)
                    key = cv2.waitKey(1) & 0xFF
                    if key in QUIT_KEYS or not window_is_visible(WINDOW_NAME):
                        break
        except KeyboardInterrupt:
            pass
    finally:
        cap.release()
        cv2.destroyAllWindows()

    if (
        recognizer is not None
        and recording_started_at is not None
        and last_frame_time_s is not None
    ):
        try:
            row_count = write_camera_csv(
                output_path=csv_path,
                observations=recognizer.observations(),
                duration_s=last_frame_time_s,
                recording_started_at=recording_started_at,
            )
        except OSError as error:
            print(f"Cannot save camera CSV: {error}", file=sys.stderr)
            return 1
        print(f"Camera CSV: {csv_path} ({row_count} rows at 20 FPS)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
