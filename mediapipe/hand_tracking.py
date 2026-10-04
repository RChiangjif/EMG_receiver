"""Real-time hand gesture recognition with MediaPipe and OpenCV."""

from __future__ import annotations

import argparse
import bisect
import csv
import json
import math
import signal
import sys
import time
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import datetime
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
DEFAULT_SESSIONS_DIRECTORY = ROOT.parent / "sessions"
VIDEO_FILENAME = "camera.mp4"
CAMERA_CSV_FILENAME = "camera.csv"
CAMERA_FRAMES_FILENAME = "camera_frames.csv"
CAMERA_TIMING_FILENAME = "camera_recordingTime.txt"
VIDEO_CODEC = "mp4v"

FPS_MEASUREMENT_WINDOW_SECONDS = 1.0
WINDOW_NAME = "MediaPipe Gesture Recognizer - Q/Esc to quit"
QUIT_KEYS = (ord("q"), 27)

HUD_FONT = cv2.FONT_HERSHEY_SIMPLEX
HUD_FONT_SCALE = 0.7
HUD_THICKNESS = 2
HUD_FPS_POSITION = (10, 30)
HUD_HANDS_POSITION = (10, 58)
HUD_RECORDING_POSITION = (10, 88)
HUD_OK_COLOR = (0, 255, 0)
HUD_WARNING_COLOR = (0, 80, 255)
HUD_RECORDING_COLOR = (0, 0, 255)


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
        "--sessions-dir",
        type=Path,
        default=DEFAULT_SESSIONS_DIRECTORY,
        help=(
            "Watch this directory for YYMMDD_N sessions created by the EXG "
            f"Start button (default: {DEFAULT_SESSIONS_DIRECTORY})."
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


def read_session_state(session_directory: Path) -> dict | None:
    """Read a complete session.json, tolerating a concurrent atomic update."""
    try:
        with (session_directory / "session.json").open(encoding="utf-8") as source:
            state = json.load(source)
    except (FileNotFoundError, OSError, json.JSONDecodeError):
        return None
    if not isinstance(state, dict):
        return None
    return state


def find_recording_session(sessions_root: Path) -> tuple[Path, dict] | None:
    """Return the newest session that is currently marked recording."""
    if not sessions_root.is_dir():
        return None
    candidates = []
    state_pattern = "[0-9][0-9][0-9][0-9][0-9][0-9]_*/session.json"
    for state_path in sessions_root.glob(state_pattern):
        state = read_session_state(state_path.parent)
        if state is None or state.get("state") != "recording":
            continue
        try:
            start_epoch_ns = int(state["start_epoch_ns"])
        except (KeyError, TypeError, ValueError):
            continue
        candidates.append((start_epoch_ns, state_path.parent, state))
    if not candidates:
        return None
    _start_epoch_ns, session_directory, state = max(candidates, key=lambda item: item[0])
    return session_directory, state


def observations_for_interval(
    observations: list[HandObservation],
    start_time_s: float,
    stop_time_s: float,
) -> list[HandObservation]:
    """Extract one recording interval and rebase MediaPipe time to zero."""
    return [
        replace(observation, time_s=observation.time_s - start_time_s)
        for observation in observations
        if start_time_s <= observation.time_s <= stop_time_s
    ]


def write_camera_timing(
    output_path: Path,
    *,
    session_state: dict,
    camera_start_epoch_ns: int,
    camera_stop_epoch_ns: int,
    frame_count: int,
    video_fps: float,
) -> None:
    """Record requested and actual camera boundaries for later alignment."""
    def isoformat(epoch_ns):
        if epoch_ns is None:
            return ""
        return (
            datetime.fromtimestamp(int(epoch_ns) / 1_000_000_000)
            .astimezone()
            .isoformat(timespec="milliseconds")
        )

    lines = [
        f"Session start time: {isoformat(session_state.get('start_epoch_ns'))}",
        f"Session start epoch ns: {session_state.get('start_epoch_ns', '')}",
        f"Session stop time: {isoformat(session_state.get('stop_epoch_ns'))}",
        f"Session stop epoch ns: {session_state.get('stop_epoch_ns') or ''}",
        f"Camera first frame time: {isoformat(camera_start_epoch_ns)}",
        f"Camera first frame epoch ns: {camera_start_epoch_ns}",
        f"Camera recording end time: {isoformat(camera_stop_epoch_ns)}",
        f"Camera recording end epoch ns: {camera_stop_epoch_ns}",
        f"Video frames: {frame_count}",
        f"Video nominal FPS: {video_fps:g}",
    ]
    with output_path.open("x", encoding="utf-8") as output:
        output.write("\n".join(lines) + "\n")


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


def capture_epoch_anchor() -> tuple[int, int]:
    """Capture Unix and monotonic clocks with midpoint error compensation."""
    before_ns = time.perf_counter_ns()
    epoch_ns = time.time_ns()
    after_ns = time.perf_counter_ns()
    return epoch_ns, (before_ns + after_ns) // 2


def monotonic_to_epoch_ns(
    epoch_anchor_ns: int,
    perf_anchor_ns: int,
    target_perf_ns: int,
) -> int:
    return epoch_anchor_ns + target_perf_ns - perf_anchor_ns


def write_camera_csv(
    output_path: Path,
    observations: list[HandObservation],
    duration_s: float,
    recording_started_at: datetime | None = None,
    recording_fps: float = CSV_RECORDING_FPS,
    *,
    recording_started_epoch_ns: int | None = None,
) -> int:
    """Resample recognition results onto a fixed-rate timeline and save them."""
    if recording_started_epoch_ns is None:
        if recording_started_at is None:
            raise ValueError("A recording start timestamp is required")
        recording_started_epoch_ns = round(recording_started_at.timestamp() * 1e9)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    observations = sorted(observations, key=lambda observation: observation.time_s)
    observation_times = [observation.time_s for observation in observations]
    final_frame_index = max(0, math.floor(max(0.0, duration_s) * recording_fps))

    with output_path.open("x", newline="", encoding="utf-8") as output_file:
        writer = csv.writer(output_file)
        writer.writerow([
            "frame_index",
            "time_s",
            "timestamp_ns",
            "timestamp_iso",
            "source_frame_time_s",
            "source_frame_timestamp_ns",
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
            timestamp_ns = recording_started_epoch_ns + round(target_time_s * 1e9)
            wall_time = datetime.fromtimestamp(timestamp_ns / 1e9).astimezone()

            if observation is None:
                observation = HandObservation(time_s=target_time_s)
                source_frame_time = ""
                source_frame_timestamp_ns = ""
            else:
                source_frame_time = f"{observation.time_s:.6f}"
                source_frame_timestamp_ns = (
                    recording_started_epoch_ns
                    + round(observation.time_s * 1e9)
                )

            writer.writerow([
                frame_index,
                f"{target_time_s:.6f}",
                timestamp_ns,
                wall_time.isoformat(timespec="milliseconds"),
                source_frame_time,
                source_frame_timestamp_ns,
                observation.gesture,
                _csv_float(observation.gesture_score),
                int(observation.hand_detected),
                _csv_float(observation.hand_x),
                _csv_float(observation.hand_y),
                observation.handedness or "",
                _csv_float(observation.handedness_score),
            ])

    return final_frame_index + 1


@dataclass
class CameraRecording:
    session_directory: Path
    session_state: dict
    writer: cv2.VideoWriter
    source_start_time_s: float
    source_last_time_s: float
    camera_start_epoch_ns: int
    video_fps: float
    frame_count: int = 0
    frame_timestamps_ns: list[int] = field(default_factory=list)


def start_camera_recording(
    session_directory: Path,
    session_state: dict,
    *,
    source_start_time_s: float,
    frame_width: int,
    frame_height: int,
    video_fps: float,
) -> CameraRecording:
    """Open the session video when EXG Start is observed."""
    video_path = session_directory / VIDEO_FILENAME
    if video_path.exists():
        raise FileExistsError(f"Camera video already exists: {video_path}")
    writer = cv2.VideoWriter(
        str(video_path),
        cv2.VideoWriter_fourcc(*VIDEO_CODEC),
        video_fps,
        (frame_width, frame_height),
    )
    if not writer.isOpened():
        writer.release()
        raise OSError(f"Cannot open camera video output: {video_path}")
    recording = CameraRecording(
        session_directory=session_directory,
        session_state=session_state,
        writer=writer,
        source_start_time_s=source_start_time_s,
        source_last_time_s=source_start_time_s,
        camera_start_epoch_ns=time.time_ns(),
        video_fps=video_fps,
    )
    print(f"Camera recording started: {video_path}", flush=True)
    return recording


def finish_camera_recording(
    recording: CameraRecording,
    *,
    observations: list[HandObservation],
) -> None:
    """Close video and save camera CSV plus the actual recording end time."""
    recording.writer.release()
    camera_stop_epoch_ns = time.time_ns()
    camera_first_frame_epoch_ns = (
        recording.frame_timestamps_ns[0]
        if recording.frame_timestamps_ns
        else recording.camera_start_epoch_ns
    )
    latest_state = read_session_state(recording.session_directory)
    if latest_state is not None:
        recording.session_state = latest_state
    interval_observations = observations_for_interval(
        observations,
        recording.source_start_time_s,
        recording.source_last_time_s,
    )
    duration_s = max(
        0.0,
        recording.source_last_time_s - recording.source_start_time_s,
    )
    camera_csv_path = recording.session_directory / CAMERA_CSV_FILENAME
    row_count = write_camera_csv(
        output_path=camera_csv_path,
        observations=interval_observations,
        duration_s=duration_s,
        recording_started_epoch_ns=camera_first_frame_epoch_ns,
    )
    frames_path = recording.session_directory / CAMERA_FRAMES_FILENAME
    with frames_path.open("x", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["video_frame_index", "timestamp_ns", "timestamp_iso"])
        for frame_index, timestamp_ns in enumerate(recording.frame_timestamps_ns):
            timestamp_iso = (
                datetime.fromtimestamp(timestamp_ns / 1_000_000_000)
                .astimezone()
                .isoformat(timespec="milliseconds")
            )
            writer.writerow([frame_index, timestamp_ns, timestamp_iso])
    timing_path = recording.session_directory / CAMERA_TIMING_FILENAME
    write_camera_timing(
        timing_path,
        session_state=recording.session_state,
        camera_start_epoch_ns=camera_first_frame_epoch_ns,
        camera_stop_epoch_ns=camera_stop_epoch_ns,
        frame_count=recording.frame_count,
        video_fps=recording.video_fps,
    )
    print(
        f"Camera recording saved: {recording.session_directory} "
        f"({recording.frame_count} video frames, {row_count} CSV rows)",
        flush=True,
    )


def draw_status(
    frame,
    display_fps: float,
    inference_fps: float,
    hand_count: int,
    minimum_fps: float,
    recording: bool = False,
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
    if recording:
        cv2.putText(
            frame,
            "REC",
            HUD_RECORDING_POSITION,
            HUD_FONT,
            HUD_FONT_SCALE,
            HUD_RECORDING_COLOR,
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

    standalone_csv_path = (
        resolve_csv_path(args.csv_output)
        if args.csv_output is not None
        else None
    )
    if standalone_csv_path is not None and standalone_csv_path.exists():
        print(f"CSV output already exists: {standalone_csv_path}", file=sys.stderr)
        return 2
    sessions_root = args.sessions_dir.expanduser().resolve()
    sessions_root.mkdir(parents=True, exist_ok=True)

    try:
        cap = open_camera(args)
    except RuntimeError as error:
        print(error, file=sys.stderr)
        return 1

    print_camera_configuration(cap, args.min_fps)

    display_fps_meter = FpsMeter()
    recognizer = None
    recording_started_at = None
    recording_started_epoch_ns = None
    last_frame_time_s = None
    active_recording = None
    shutdown_requested = False
    previous_sigterm_handler = signal.getsignal(signal.SIGTERM)

    def request_shutdown(_signum, _frame):
        nonlocal shutdown_requested
        shutdown_requested = True

    signal.signal(signal.SIGTERM, request_shutdown)

    try:
        try:
            recognizer = MediaPipeGestureRecognizer(
                model_path=model_path,
                max_hands=args.max_hands,
                gesture_confidence=args.gesture_confidence,
            )
            with recognizer:
                while cap.isOpened() and not shutdown_requested:
                    ok, frame = cap.read()
                    if not ok:
                        print("Camera stopped returning frames.", file=sys.stderr)
                        break

                    if args.mirror:
                        frame = cv2.flip(frame, 1)
                    recording_frame = frame.copy()

                    epoch_anchor = (
                        capture_epoch_anchor()
                        if recording_started_epoch_ns is None
                        else None
                    )
                    last_frame_time_s = recognizer.submit(frame)
                    if recording_started_epoch_ns is None:
                        started_perf_ns = recognizer.started_perf_ns
                        if started_perf_ns is None:
                            raise RuntimeError("MediaPipe monotonic clock did not start")
                        assert epoch_anchor is not None
                        recording_started_epoch_ns = monotonic_to_epoch_ns(
                            epoch_anchor[0], epoch_anchor[1], started_perf_ns
                        )
                        recording_started_at = datetime.fromtimestamp(
                            recording_started_epoch_ns / 1e9
                        ).astimezone()
                    stats = recognizer.draw_latest(frame)

                    if active_recording is not None:
                        current_state = read_session_state(
                            active_recording.session_directory
                        )
                        if (
                            current_state is not None
                            and current_state.get("state") == "stopped"
                        ):
                            completed_recording = active_recording
                            active_recording = None
                            try:
                                finish_camera_recording(
                                    completed_recording,
                                    observations=recognizer.observations(),
                                )
                            except OSError as error:
                                print(
                                    f"Cannot finish camera recording: {error}",
                                    file=sys.stderr,
                                )

                    if active_recording is None:
                        pending_session = find_recording_session(sessions_root)
                        if pending_session is not None:
                            session_directory, session_state = pending_session
                            try:
                                negotiated_fps = cap.get(cv2.CAP_PROP_FPS)
                                video_fps = (
                                    negotiated_fps
                                    if negotiated_fps > 0
                                    else float(args.fps)
                                )
                                active_recording = start_camera_recording(
                                    session_directory,
                                    session_state,
                                    source_start_time_s=last_frame_time_s,
                                    frame_width=recording_frame.shape[1],
                                    frame_height=recording_frame.shape[0],
                                    video_fps=video_fps,
                                )
                            except (OSError, ValueError) as error:
                                print(
                                    f"Cannot start camera recording: {error}",
                                    file=sys.stderr,
                                )

                    if active_recording is not None:
                        active_recording.writer.write(recording_frame)
                        active_recording.frame_timestamps_ns.append(time.time_ns())
                        active_recording.frame_count += 1
                        active_recording.source_last_time_s = last_frame_time_s

                    display_fps = display_fps_meter.tick()
                    draw_status(
                        frame,
                        display_fps=display_fps,
                        inference_fps=stats.inference_fps,
                        hand_count=stats.hand_count,
                        minimum_fps=args.min_fps,
                        recording=active_recording is not None,
                    )

                    cv2.imshow(WINDOW_NAME, frame)
                    key = cv2.waitKey(1) & 0xFF
                    if key in QUIT_KEYS or not window_is_visible(WINDOW_NAME):
                        break
        except KeyboardInterrupt:
            pass
    finally:
        if active_recording is not None and recognizer is not None:
            try:
                finish_camera_recording(
                    active_recording,
                    observations=recognizer.observations(),
                )
            except OSError as error:
                print(f"Cannot finish camera recording: {error}", file=sys.stderr)
        signal.signal(signal.SIGTERM, previous_sigterm_handler)
        cap.release()
        cv2.destroyAllWindows()

    if (
        standalone_csv_path is not None
        and recognizer is not None
        and recording_started_at is not None
        and recording_started_epoch_ns is not None
        and last_frame_time_s is not None
    ):
        try:
            row_count = write_camera_csv(
                output_path=standalone_csv_path,
                observations=recognizer.observations(),
                duration_s=last_frame_time_s,
                recording_started_at=recording_started_at,
                recording_started_epoch_ns=recording_started_epoch_ns,
            )
        except OSError as error:
            print(f"Cannot save camera CSV: {error}", file=sys.stderr)
            return 1
        print(
            f"Camera CSV: {standalone_csv_path} "
            f"({row_count} rows at 20 FPS)"
        )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
