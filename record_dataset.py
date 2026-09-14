"""Record EMG and MediaPipe together, align them, and build training datasets."""

from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

import cv2


ROOT = Path(__file__).resolve().parent
MEDIAPIPE_APP_DIRECTORY = ROOT / "mediapipe"
# mediapipe_recognizer.py is an application module next to this repository's
# model files; the installed `mediapipe` package remains a separate dependency.
sys.path.insert(0, str(MEDIAPIPE_APP_DIRECTORY))

from dataset_builder import (  # noqa: E402
    CameraSample,
    DatasetConfig,
    build_dataset,
    detect_synchronization_events,
    write_raw_camera_csv,
    write_raw_emg_csv,
)
from emg_capture import (  # noqa: E402
    EMG_INPUT_HAS_VALUE,
    EMGCapture,
    FS_EXG,
    zero_inactive_emg_inputs,
)
from emg_waveform_view import EMGWaveformView  # noqa: E402
from mediapipe_recognizer import MediaPipeGestureRecognizer  # noqa: E402


DEFAULT_MODEL = MEDIAPIPE_APP_DIRECTORY / "models" / "gesture_recognizer.task"
DEFAULT_OUTPUT_ROOT = ROOT / "data"
DEFAULT_DEVICE_NAME = "EXG_34DA4082"
WINDOW_NAME = "Synchronized EMG + MediaPipe capture (Q/Esc to stop)"
CHANNEL_NAMES = ("CH1", "CH2", "CH3", "CH4")
WAVEFORM_WINDOW_SECONDS = 15.0
WAVEFORM_REFRESH_SECONDS = 0.05


def _write_json(path: Path, payload: object, *, exclusive: bool = False) -> None:
    mode = "x" if exclusive else "w"
    with path.open(mode, encoding="utf-8") as destination:
        json.dump(payload, destination, indent=2, ensure_ascii=False)
        destination.write("\n")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Record synchronized EMG and MediaPipe ground-truth labels."
    )
    parser.add_argument("--device-name", default=DEFAULT_DEVICE_NAME)
    parser.add_argument("--camera", default="0", help="Camera index or device path.")
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    parser.add_argument("--session-id", help="Default: session_YYYYMMDD_HHMMSS")
    parser.add_argument(
        "--duration",
        type=float,
        default=0.0,
        help="Automatically stop after this many seconds; 0 waits for Q/Esc.",
    )
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=480)
    parser.add_argument("--fps", type=float, default=30.0)
    parser.add_argument("--connect-timeout", type=float, default=30.0)
    parser.add_argument(
        "--calibration-seconds",
        type=float,
        default=10.0,
        help="Wait this long after EMG connects before recording; keep the arm relaxed.",
    )
    parser.add_argument("--search-seconds", type=float, default=10.0)
    parser.add_argument("--settle-seconds", type=float, default=0.20)
    parser.add_argument("--emg-wave-z", type=float, default=7.0)
    parser.add_argument("--camera-wave-speed", type=float, default=0.40)
    parser.add_argument("--gesture-confidence", type=float, default=0.50)
    parser.add_argument("--ground-truth-confidence", type=float, default=0.60)
    parser.add_argument("--mirror", action="store_true")
    parser.add_argument("--no-display", action="store_true")
    return parser.parse_args()


def validate_args(args: argparse.Namespace) -> str | None:
    if args.width <= 0 or args.height <= 0 or args.fps <= 0:
        return "--width, --height, and --fps must be positive"
    if (
        args.duration < 0
        or args.calibration_seconds < 0
        or args.connect_timeout <= 0
        or args.search_seconds <= 0
    ):
        return "--duration and --calibration-seconds cannot be negative; timeouts must be positive"
    if args.emg_wave_z <= 0 or args.camera_wave_speed <= 0:
        return "wave detection thresholds must be positive"
    if args.duration and args.duration <= args.search_seconds + args.settle_seconds:
        return "--duration must leave recording time after the synchronization interval"
    if not 0 <= args.gesture_confidence <= 1 or not 0 <= args.ground_truth_confidence <= 1:
        return "confidence values must be between 0 and 1"
    return None


def _camera_source(value: str) -> int | str:
    return int(value) if value.isdigit() else value


def _open_camera(args: argparse.Namespace) -> cv2.VideoCapture:
    source = _camera_source(args.camera)
    cap = cv2.VideoCapture(source, cv2.CAP_V4L2)
    if not cap.isOpened():
        cap.release()
        cap = cv2.VideoCapture(source)
    if not cap.isOpened():
        raise RuntimeError(f"cannot open camera {args.camera!r}")
    cap.set(cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG"))
    cap.set(cv2.CAP_PROP_FRAME_WIDTH, args.width)
    cap.set(cv2.CAP_PROP_FRAME_HEIGHT, args.height)
    cap.set(cv2.CAP_PROP_FPS, args.fps)
    cap.set(cv2.CAP_PROP_BUFFERSIZE, 2)
    return cap


def _show_live_waveform(
    waveform: EMGWaveformView,
    emg: EMGCapture,
    *,
    status: str,
) -> None:
    maximum_samples = max(1, math.ceil(FS_EXG * waveform.window_seconds))
    times, _sample_ids, channels = emg.tail_snapshot(maximum_samples)
    waveform.show(times, zero_inactive_emg_inputs(channels), status=status)


def _calibrate_emg(
    emg: EMGCapture,
    seconds: float,
    waveform: EMGWaveformView | None = None,
) -> None:
    if seconds <= 0:
        return
    print(
        f"EMG connected. Keep your arm relaxed for {seconds:g} seconds of calibration; "
        "do not perform the synchronization wave yet."
    )
    if waveform is not None:
        waveform.reset("Keep the arm relaxed; calibration samples are not saved")
        waveform.add_marker(
            0.0,
            "CALIBRATION START",
            waveform.MARKER_COLORS["calibration"],
        )
    deadline = time.monotonic() + seconds
    last_second: int | None = None
    while True:
        emg.check_error()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        displayed_second = math.ceil(remaining)
        if displayed_second != last_second:
            print(f"EMG calibration: {displayed_second}s remaining")
            last_second = displayed_second
        if waveform is not None:
            _show_live_waveform(
                waveform,
                emg,
                status=f"CALIBRATION: relax ({displayed_second}s remaining)",
            )
            key = cv2.waitKey(1) & 0xFF
            if key in (ord("q"), 27):
                raise KeyboardInterrupt
        time.sleep(min(0.20, remaining))
    if waveform is not None:
        calibration_times, _sample_ids, _channels = emg.tail_snapshot(
            max(1, math.ceil(FS_EXG * waveform.window_seconds))
        )
        calibration_end_s = float(calibration_times[-1]) if len(calibration_times) else seconds
        waveform.add_marker(
            calibration_end_s,
            "CALIBRATION END",
            waveform.MARKER_COLORS["calibration"],
        )
        _show_live_waveform(waveform, emg, status="CALIBRATION COMPLETE")
        cv2.waitKey(1)
    print("EMG calibration complete. Recording and the synchronization-wave window will start now.")


def _next_session_directory(root: Path, requested_id: str | None) -> tuple[str, Path]:
    root = root.expanduser().resolve()
    base = requested_id or f"session_{datetime.now():%Y%m%d_%H%M%S}"
    if Path(base).name != base or not base.strip():
        raise ValueError("--session-id must be a single non-empty directory name")
    candidate = root / base
    if requested_id:
        if candidate.exists():
            raise FileExistsError(f"session output already exists: {candidate}")
        return base, candidate
    suffix = 2
    while candidate.exists():
        candidate = root / f"{base}_{suffix}"
        suffix += 1
    return candidate.name, candidate


def _as_camera_samples(observations) -> list[CameraSample]:
    return [
        CameraSample(
            time_s=observation.time_s,
            gesture=observation.gesture,
            gesture_score=observation.gesture_score,
            hand_detected=observation.hand_detected,
            hand_x=observation.hand_x,
            hand_y=observation.hand_y,
            handedness=observation.handedness,
            handedness_score=observation.handedness_score,
            landmarks_xyz=observation.landmarks_xyz,
        )
        for observation in observations
    ]


def _add_gesture_transition_markers(
    waveform: EMGWaveformView,
    observations,
    *,
    start_index: int,
    last_valid_gesture: str | None,
    gesture_start_s: float,
    minimum_confidence: float,
) -> tuple[int, str | None]:
    """Add OPEN/FIST changes after synchronization and return cursor state."""
    for observation in observations[start_index:]:
        if observation.time_s < gesture_start_s:
            continue
        valid_gesture = (
            observation.hand_detected
            and observation.gesture in {"OPEN", "FIST"}
            and observation.gesture_score is not None
            and observation.gesture_score >= minimum_confidence
        )
        if valid_gesture and observation.gesture != last_valid_gesture:
            waveform.add_marker(
                observation.time_s,
                observation.gesture,
                waveform.MARKER_COLORS[observation.gesture.lower()],
            )
            last_valid_gesture = observation.gesture
    return len(observations), last_valid_gesture


def _draw_capture_prompt(frame, elapsed_s: float, search_seconds: float, emg_samples: int) -> None:
    if elapsed_s <= search_seconds:
        remaining = max(0, math.ceil(search_seconds - elapsed_s))
        message = f"SYNC: perform ONE forceful wave ({remaining}s left)"
        color = (0, 180, 255)
    else:
        message = "CAPTURE: alternate OPEN and FIST; Q/Esc stops"
        color = (0, 255, 0)
    cv2.rectangle(frame, (0, 0), (frame.shape[1], 70), (20, 20, 20), -1)
    cv2.putText(frame, message, (10, 28), cv2.FONT_HERSHEY_SIMPLEX, 0.62, color, 2, cv2.LINE_AA)
    cv2.putText(
        frame,
        f"time {elapsed_s:6.1f}s | EMG samples {emg_samples}",
        (10, 57),
        cv2.FONT_HERSHEY_SIMPLEX,
        0.58,
        (230, 230, 230),
        1,
        cv2.LINE_AA,
    )


def main() -> int:
    args = parse_args()
    error = validate_args(args)
    if error:
        print(error, file=sys.stderr)
        return 2
    model_path = args.model.expanduser().resolve()
    if not model_path.is_file():
        print(f"MediaPipe model not found: {model_path}", file=sys.stderr)
        return 2
    try:
        session_id, session_directory = _next_session_directory(args.output_root, args.session_id)
    except (OSError, ValueError, RuntimeError) as open_error:
        print(open_error, file=sys.stderr)
        return 1

    config = DatasetConfig(
        search_seconds=args.search_seconds,
        settle_after_wave_s=args.settle_seconds,
        ground_truth_confidence=args.ground_truth_confidence,
        emg_wave_high_z=args.emg_wave_z,
        camera_wave_minimum_speed=args.camera_wave_speed,
    )

    emg = EMGCapture(args.device_name, status_callback=lambda message: print(f"[EMG] {message}"))
    waveform = (
        None
        if args.no_display
        else EMGWaveformView(
            CHANNEL_NAMES,
            EMG_INPUT_HAS_VALUE,
            window_seconds=WAVEFORM_WINDOW_SECONDS,
        )
    )
    cap: cv2.VideoCapture | None = None
    recognizer: MediaPipeGestureRecognizer | None = None
    capture_started = False
    recording_started_at: datetime | None = None
    capture_error: BaseException | None = None

    try:
        emg.start()
        emg.wait_until_ready(args.connect_timeout)
        recognizer = MediaPipeGestureRecognizer(
            model_path=model_path,
            max_hands=1,
            gesture_confidence=args.gesture_confidence,
        )
        if waveform is not None:
            emg.begin_recording()
        try:
            _calibrate_emg(emg, args.calibration_seconds, waveform)
        finally:
            if waveform is not None:
                emg.end_recording()
        cap = _open_camera(args)
        session_directory.mkdir(parents=True, exist_ok=False)
        emg.begin_recording()
        capture_started = True
        recording_started_at = datetime.now().astimezone()
        print("Recording started. Perform exactly one forceful wave during the first 10 seconds.")

        processed_observations = 0
        last_valid_gesture: str | None = None
        sync_window_marked = False
        synchronization_checked = False
        last_waveform_rendered_at = 0.0
        if waveform is not None:
            waveform.reset("Calibration completed before recording t=0")
            waveform.add_marker(
                0.0,
                "SYNC WINDOW START",
                waveform.MARKER_COLORS["sync"],
            )

        while cap.isOpened():
            ok, frame = cap.read()
            if not ok:
                raise RuntimeError("camera stopped returning frames")
            if args.mirror:
                frame = cv2.flip(frame, 1)
            frame_time_s = recognizer.submit(frame)
            stats = recognizer.draw_latest(frame)
            emg.check_error()
            emg_sample_count = emg.sample_count

            observations = recognizer.observations()
            if waveform is not None:
                processed_observations, last_valid_gesture = (
                    _add_gesture_transition_markers(
                        waveform,
                        observations,
                        start_index=processed_observations,
                        last_valid_gesture=last_valid_gesture,
                        gesture_start_s=args.search_seconds,
                        minimum_confidence=args.ground_truth_confidence,
                    )
                )

                if not sync_window_marked and frame_time_s >= args.search_seconds:
                    waveform.add_marker(
                        args.search_seconds,
                        "SYNC WINDOW END",
                        waveform.MARKER_COLORS["sync"],
                    )
                    sync_window_marked = True

                live_sync_check_time = (
                    args.search_seconds + config.synchronization_match_margin_s + 0.25
                )
                if not synchronization_checked and frame_time_s >= live_sync_check_time:
                    samples = _as_camera_samples(observations)
                    live_emg_times, _live_ids, live_channels = emg.snapshot()
                    live_channels = zero_inactive_emg_inputs(live_channels)
                    try:
                        emg_event, camera_event = detect_synchronization_events(
                            emg_time_s=live_emg_times,
                            emg_channels=live_channels,
                            channel_names=list(CHANNEL_NAMES),
                            camera_samples=samples,
                            config=config,
                        )
                    except (ValueError, RuntimeError) as sync_error:
                        waveform.note = f"Synchronization check failed: {sync_error}"
                        waveform.add_marker(
                            args.search_seconds,
                            "SYNC FAILED",
                            waveform.MARKER_COLORS["error"],
                        )
                    else:
                        end_delta_s = abs(emg_event.end_s - camera_event.end_s)
                        waveform.note = (
                            f"Sync OK ({camera_event.detection_method}); "
                            f"end delta={end_delta_s:.3f}s"
                        )
                        waveform.add_marker(
                            camera_event.start_s,
                            "CAM WAVE START",
                            waveform.MARKER_COLORS["sync"],
                        )
                        waveform.add_marker(
                            camera_event.end_s,
                            "CAM WAVE END",
                            waveform.MARKER_COLORS["sync"],
                        )
                        waveform.add_marker(
                            emg_event.start_s,
                            "EMG BURST START",
                            waveform.MARKER_COLORS["emg_sync"],
                        )
                        waveform.add_marker(
                            emg_event.end_s,
                            "EMG BURST END",
                            waveform.MARKER_COLORS["emg_sync"],
                        )
                    synchronization_checked = True

                now = time.monotonic()
                if now - last_waveform_rendered_at >= WAVEFORM_REFRESH_SECONDS:
                    phase = "SYNC WAVE" if frame_time_s <= args.search_seconds else "GESTURE CAPTURE"
                    _show_live_waveform(
                        waveform,
                        emg,
                        status=f"{phase} | t={frame_time_s:6.2f}s | samples={emg_sample_count}",
                    )
                    last_waveform_rendered_at = now

            if not args.no_display:
                _draw_capture_prompt(frame, frame_time_s, args.search_seconds, emg_sample_count)
                cv2.putText(
                    frame,
                    f"MediaPipe {stats.inference_fps:.1f} FPS",
                    (frame.shape[1] - 220, frame.shape[0] - 15),
                    cv2.FONT_HERSHEY_SIMPLEX,
                    0.55,
                    (255, 255, 255),
                    1,
                    cv2.LINE_AA,
                )
                cv2.imshow(WINDOW_NAME, frame)
                key = cv2.waitKey(1) & 0xFF
                if key in (ord("q"), 27):
                    break
                try:
                    if cv2.getWindowProperty(WINDOW_NAME, cv2.WND_PROP_VISIBLE) < 1:
                        break
                except cv2.error:
                    break
            if args.duration and frame_time_s >= args.duration:
                break
    except KeyboardInterrupt:
        pass
    except Exception as run_error:
        capture_error = run_error
    finally:
        if capture_started:
            emg.end_recording()
        if cap is not None:
            cap.release()
        if not args.no_display:
            cv2.destroyAllWindows()
        if recognizer is not None:
            try:
                recognizer.close()
            except Exception as close_error:
                capture_error = capture_error or close_error
        emg.close()

    if not capture_started or recognizer is None or recording_started_at is None:
        print(f"Capture did not start: {capture_error or 'unknown error'}", file=sys.stderr)
        return 1

    emg_times, sample_ids, channels = emg.snapshot()
    channels = zero_inactive_emg_inputs(channels)
    camera_samples = _as_camera_samples(recognizer.observations())
    raw_emg_path = session_directory / "raw_emg.csv"
    raw_camera_path = session_directory / "raw_camera.csv"
    capture_metadata_path = session_directory / "capture.json"
    try:
        write_raw_emg_csv(raw_emg_path, emg_times, sample_ids, channels, CHANNEL_NAMES)
        write_raw_camera_csv(raw_camera_path, camera_samples)
        capture_metadata = {
            "session_id": session_id,
            "recording_started_at": recording_started_at.isoformat(timespec="milliseconds"),
            "device_name": args.device_name,
            "camera": args.camera,
            "emg_sample_rate": FS_EXG,
            "emg_calibration_seconds": args.calibration_seconds,
            "emg_input_has_value": {
                f"CH{index + 1}": has_value
                for index, has_value in enumerate(EMG_INPUT_HAS_VALUE)
            },
            "emg_rows": len(emg_times),
            "camera_results": len(camera_samples),
            "capture_error": None if capture_error is None else str(capture_error),
            "synchronization": {
                "status": "pending" if capture_error is None else "not_attempted",
                "succeeded": False,
                "error": (
                    None
                    if capture_error is None
                    else f"not attempted because capture failed: {capture_error}"
                ),
                "summary": None,
            },
        }
        _write_json(capture_metadata_path, capture_metadata, exclusive=True)
    except OSError as save_error:
        print(f"Cannot save raw capture: {save_error}", file=sys.stderr)
        return 1

    print(f"Raw capture saved under {session_directory}")
    if capture_error is not None:
        print(f"Capture ended with an error; raw files were preserved: {capture_error}", file=sys.stderr)
        return 1

    capture_metadata["synchronization"] = {
        "status": "in_progress",
        "succeeded": False,
        "error": None,
        "summary": None,
    }
    try:
        _write_json(capture_metadata_path, capture_metadata)
    except OSError as status_error:
        print(f"Cannot update synchronization status: {status_error}", file=sys.stderr)
        return 1

    try:
        summary = build_dataset(
            emg_time_s=emg_times,
            emg_sample_ids=sample_ids,
            emg_channels=channels,
            channel_names=list(CHANNEL_NAMES),
            camera_samples=camera_samples,
            output_directory=session_directory,
            session_id=session_id,
            config=config,
        )
    except (OSError, ValueError, RuntimeError) as build_error:
        capture_metadata["synchronization"] = {
            "status": "failed",
            "succeeded": False,
            "error": str(build_error),
            "summary": None,
        }
        try:
            _write_json(capture_metadata_path, capture_metadata)
        except OSError as status_error:
            print(f"Cannot save synchronization failure status: {status_error}", file=sys.stderr)
        print(
            "Synchronization/dataset build failed, but raw files were kept. "
            f"Adjust detector thresholds and rerun dataset_builder.py: {build_error}",
            file=sys.stderr,
        )
        return 1

    capture_metadata["synchronization"] = {
        "status": "succeeded",
        "succeeded": True,
        "error": None,
        "summary": asdict(summary),
    }
    try:
        _write_json(capture_metadata_path, capture_metadata)
    except OSError as status_error:
        print(f"Cannot save synchronization success status: {status_error}", file=sys.stderr)
        return 1

    print(json.dumps(asdict(summary), indent=2, ensure_ascii=False))
    print(f"Dataset ready: {session_directory}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
