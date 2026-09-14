"""Align EMG and MediaPipe timelines and produce model-ready window datasets."""

from __future__ import annotations

import argparse
import csv
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

import numpy as np

from camera_wave_detector import CameraWaveEvent, detect_camera_wave
from emg_wave_detector import EMGWaveEvent, detect_emg_wave, read_emg_csv


STATE_LABELS = {"OPEN": 0, "FIST": 1}
INTENT_LABELS = {"NONE": 0, "OPEN_SOON": 1, "FIST_SOON": 2}


@dataclass(frozen=True)
class CameraSample:
    time_s: float
    gesture: str = "OTHER"
    gesture_score: float | None = None
    hand_detected: bool = False
    hand_x: float | None = None
    hand_y: float | None = None
    handedness: str | None = None
    handedness_score: float | None = None
    landmarks_xyz: tuple[float, ...] = ()


@dataclass(frozen=True)
class DatasetConfig:
    sample_rate: float = 250.0
    search_seconds: float = 10.0
    settle_after_wave_s: float = 0.20
    emg_wave_high_z: float = 7.0
    camera_wave_minimum_speed: float = 0.40
    synchronization_match_margin_s: float = 1.50
    matched_emg_wave_high_z: float = 1.50
    matched_emg_wave_low_z: float = 0.75
    maximum_wave_end_delta_s: float = 0.75
    ground_truth_confidence: float = 0.60
    maximum_camera_age_s: float = 0.12
    state_window_s: float = 0.20
    state_hop_s: float = 0.05
    state_minimum_purity: float = 0.80
    intent_history_s: float = 1.00
    intent_hop_s: float = 0.05
    intent_minimum_lead_s: float = 0.08
    intent_horizon_s: float = 0.50
    intent_stable_state_s: float = 0.25
    intent_none_ratio: float = 2.0


@dataclass(frozen=True)
class BuildSummary:
    emg_wave: EMGWaveEvent
    camera_wave: CameraWaveEvent
    emg_cut_s: float
    camera_cut_s: float
    common_duration_s: float
    aligned_rows: int
    labeled_rows: int
    state_windows: int
    intent_windows: int
    transition_count: int


def _optional_float(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    return float(value)


def read_camera_samples(path: Path) -> list[CameraSample]:
    samples: list[CameraSample] = []
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if not reader.fieldnames or "time_s" not in reader.fieldnames:
            raise ValueError("camera CSV must contain time_s")
        landmark_columns = [f"landmark_{index}_{axis}" for index in range(21) for axis in "xyz"]
        has_landmarks = all(name in reader.fieldnames for name in landmark_columns)
        for row in reader:
            detected_text = row.get("hand_detected", "0").strip().lower()
            landmarks = (
                tuple(float(row[name]) for name in landmark_columns)
                if has_landmarks and all(row[name] for name in landmark_columns)
                else ()
            )
            samples.append(
                CameraSample(
                    time_s=float(row["time_s"]),
                    gesture=row.get("gesture", "OTHER") or "OTHER",
                    gesture_score=_optional_float(row.get("gesture_score")),
                    hand_detected=detected_text in {"1", "true", "yes"},
                    hand_x=_optional_float(row.get("hand_x")),
                    hand_y=_optional_float(row.get("hand_y")),
                    handedness=row.get("handedness") or None,
                    handedness_score=_optional_float(row.get("handedness_score")),
                    landmarks_xyz=landmarks,
                )
            )
    return samples


def write_raw_emg_csv(
    path: Path,
    time_s: np.ndarray,
    sample_ids: np.ndarray,
    channels: np.ndarray,
    channel_names: Iterable[str],
) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    names = list(channel_names)
    with path.open("x", newline="", encoding="utf-8") as destination:
        writer = csv.writer(destination)
        writer.writerow(["time_s", "sample_id", *names])
        for index in range(len(time_s)):
            writer.writerow(
                [
                    f"{float(time_s[index]):.6f}",
                    int(sample_ids[index]),
                    *[f"{float(value):.12g}" for value in channels[index]],
                ]
            )


def write_raw_camera_csv(path: Path, samples: Iterable[CameraSample]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    landmark_columns = [f"landmark_{index}_{axis}" for index in range(21) for axis in "xyz"]
    count = 0
    with path.open("x", newline="", encoding="utf-8") as destination:
        writer = csv.writer(destination)
        writer.writerow(
            [
                "frame_index",
                "time_s",
                "gesture",
                "gesture_score",
                "hand_detected",
                "hand_x",
                "hand_y",
                "handedness",
                "handedness_score",
                *landmark_columns,
            ]
        )
        for frame_index, sample in enumerate(sorted(samples, key=lambda item: item.time_s)):
            landmark_values: list[str] = []
            if len(sample.landmarks_xyz) == 63:
                landmark_values = [f"{value:.7f}" for value in sample.landmarks_xyz]
            else:
                landmark_values = [""] * 63
            writer.writerow(
                [
                    frame_index,
                    f"{sample.time_s:.6f}",
                    sample.gesture,
                    "" if sample.gesture_score is None else f"{sample.gesture_score:.6f}",
                    int(sample.hand_detected),
                    "" if sample.hand_x is None else f"{sample.hand_x:.7f}",
                    "" if sample.hand_y is None else f"{sample.hand_y:.7f}",
                    sample.handedness or "",
                    "" if sample.handedness_score is None else f"{sample.handedness_score:.6f}",
                    *landmark_values,
                ]
            )
            count += 1
    return count


def _nearest_camera_indices(emg_times: np.ndarray, camera_times: np.ndarray) -> np.ndarray:
    right = np.searchsorted(camera_times, emg_times, side="left")
    right = np.clip(right, 0, len(camera_times) - 1)
    left = np.maximum(right - 1, 0)
    choose_left = np.abs(emg_times - camera_times[left]) <= np.abs(camera_times[right] - emg_times)
    return np.where(choose_left, left, right)


def _is_contiguous(times: np.ndarray, expected_duration: float, sample_rate: float) -> bool:
    if len(times) < 2:
        return False
    actual = float(times[-1] - times[0] + 1.0 / sample_rate)
    return abs(actual - expected_duration) <= max(2.0 / sample_rate, expected_duration * 0.08)


def _build_state_windows(
    signal: np.ndarray,
    labels: np.ndarray,
    times: np.ndarray,
    config: DatasetConfig,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    width = max(2, round(config.state_window_s * config.sample_rate))
    hop = max(1, round(config.state_hop_s * config.sample_rate))
    xs: list[np.ndarray] = []
    ys: list[int] = []
    end_times: list[float] = []
    for stop in range(width, len(signal) + 1, hop):
        start = stop - width
        window_labels = labels[start:stop]
        target = int(labels[stop - 1])
        if target not in STATE_LABELS.values():
            continue
        purity = float(np.mean(window_labels == target))
        if purity < config.state_minimum_purity:
            continue
        if not _is_contiguous(times[start:stop], config.state_window_s, config.sample_rate):
            continue
        xs.append(signal[start:stop].astype(np.float32, copy=False))
        ys.append(target)
        end_times.append(float(times[stop - 1]))
    shape = (0, width, signal.shape[1])
    return (
        np.stack(xs) if xs else np.empty(shape, dtype=np.float32),
        np.asarray(ys, dtype=np.int64),
        np.asarray(end_times, dtype=np.float64),
    )


def _stable_runs(labels: np.ndarray, minimum_samples: int) -> list[tuple[int, int, int]]:
    runs: list[tuple[int, int, int]] = []
    start = 0
    for index in range(1, len(labels) + 1):
        if index < len(labels) and labels[index] == labels[start]:
            continue
        label = int(labels[start])
        if label in STATE_LABELS.values() and index - start >= minimum_samples:
            runs.append((start, index, label))
        start = index
    return runs


def _find_transitions(
    labels: np.ndarray,
    times: np.ndarray,
    config: DatasetConfig,
) -> list[tuple[float, int]]:
    stable_samples = max(2, round(config.intent_stable_state_s * config.sample_rate))
    stable = _stable_runs(labels, stable_samples)
    transitions: list[tuple[float, int]] = []
    for previous, current in zip(stable[:-1], stable[1:]):
        _, previous_stop, previous_label = previous
        current_start, _, current_label = current
        if previous_label == current_label:
            continue
        gap_s = float(times[current_start] - times[previous_stop - 1])
        if gap_s <= max(1.0, config.intent_horizon_s * 2.0):
            transitions.append((float(times[current_start]), current_label))
    return transitions


def _build_intent_windows(
    signal: np.ndarray,
    labels: np.ndarray,
    times: np.ndarray,
    config: DatasetConfig,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, list[tuple[float, int]]]:
    width = max(2, round(config.intent_history_s * config.sample_rate))
    hop = max(1, round(config.intent_hop_s * config.sample_rate))
    transitions = _find_transitions(labels, times, config)
    event_times = np.asarray([event[0] for event in transitions], dtype=float)
    xs: list[np.ndarray] = []
    ys: list[int] = []
    end_times: list[float] = []
    time_to_event: list[float] = []
    negative_positions: list[int] = []

    for stop in range(width, len(signal) + 1, hop):
        start = stop - width
        if not _is_contiguous(times[start:stop], config.intent_history_s, config.sample_rate):
            continue
        end_time = float(times[stop - 1])
        target = 0
        delta = np.nan
        if len(event_times):
            next_index = int(np.searchsorted(event_times, end_time, side="right"))
            if next_index < len(event_times):
                delta = float(event_times[next_index] - end_time)
                if config.intent_minimum_lead_s <= delta <= config.intent_horizon_s:
                    target = int(transitions[next_index][1]) + 1
            if target == 0 and float(np.min(np.abs(event_times - end_time))) < 0.30:
                continue
        xs.append(signal[start:stop].astype(np.float32, copy=False))
        ys.append(target)
        end_times.append(end_time)
        time_to_event.append(delta)
        if target == 0:
            negative_positions.append(len(ys) - 1)

    positive_count = sum(label != 0 for label in ys)
    if positive_count and config.intent_none_ratio >= 0:
        keep_negative = int(round(positive_count * config.intent_none_ratio))
        if len(negative_positions) > keep_negative:
            selected = set(
                np.asarray(negative_positions)[
                    np.linspace(0, len(negative_positions) - 1, keep_negative, dtype=int)
                ].tolist()
            )
            keep = [index for index, label in enumerate(ys) if label != 0 or index in selected]
            xs = [xs[index] for index in keep]
            ys = [ys[index] for index in keep]
            end_times = [end_times[index] for index in keep]
            time_to_event = [time_to_event[index] for index in keep]

    shape = (0, width, signal.shape[1])
    return (
        np.stack(xs) if xs else np.empty(shape, dtype=np.float32),
        np.asarray(ys, dtype=np.int64),
        np.asarray(end_times, dtype=np.float64),
        np.asarray(time_to_event, dtype=np.float64),
        transitions,
    )


def detect_synchronization_events(
    *,
    emg_time_s: np.ndarray,
    emg_channels: np.ndarray,
    channel_names: list[str],
    camera_samples: list[CameraSample],
    config: DatasetConfig = DatasetConfig(),
) -> tuple[EMGWaveEvent, CameraWaveEvent]:
    """Find a time-matched camera wave and EMG burst without writing files."""
    if not camera_samples:
        raise ValueError("camera recording has no recognition results")
    if len(emg_time_s) != len(emg_channels) or not len(emg_time_s):
        raise ValueError("EMG times and channels must contain the same nonzero row count")
    camera_samples = sorted(camera_samples, key=lambda item: item.time_s)
    camera_time = np.asarray([sample.time_s for sample in camera_samples])
    camera_x = np.asarray(
        [np.nan if sample.hand_x is None else sample.hand_x for sample in camera_samples]
    )
    camera_y = np.asarray(
        [np.nan if sample.hand_y is None else sample.hand_y for sample in camera_samples]
    )
    camera_detected = np.asarray([sample.hand_detected for sample in camera_samples])

    camera_wave = detect_camera_wave(
        camera_time,
        camera_x,
        camera_y,
        camera_detected,
        search_seconds=config.search_seconds,
        minimum_speed=config.camera_wave_minimum_speed,
    )
    emg_match_start = max(
        float(emg_time_s[0]),
        camera_wave.start_s - config.synchronization_match_margin_s,
    )
    emg_match_end = min(
        float(emg_time_s[-1]),
        camera_wave.end_s + config.synchronization_match_margin_s,
    )
    emg_match = (emg_time_s >= emg_match_start) & (emg_time_s <= emg_match_end)
    if np.count_nonzero(emg_match) < int(config.sample_rate * 0.5):
        raise ValueError("too little EMG data overlaps the detected camera synchronization wave")
    emg_wave = detect_emg_wave(
        emg_time_s[emg_match],
        emg_channels[emg_match],
        channel_names=channel_names,
        sample_rate=config.sample_rate,
        search_seconds=emg_match_end - emg_match_start,
        high_z=min(config.emg_wave_high_z, config.matched_emg_wave_high_z),
        low_z=config.matched_emg_wave_low_z,
        minimum_duration_s=0.10,
        event_start_s=camera_wave.start_s,
        event_end_s=camera_wave.end_s,
    )
    wave_end_delta_s = abs(emg_wave.end_s - camera_wave.end_s)
    if wave_end_delta_s > config.maximum_wave_end_delta_s:
        raise ValueError(
            "camera and EMG synchronization events do not coincide: "
            f"camera ended at {camera_wave.end_s:.3f}s, EMG ended at {emg_wave.end_s:.3f}s"
        )
    return emg_wave, camera_wave


def build_dataset(
    *,
    emg_time_s: np.ndarray,
    emg_sample_ids: np.ndarray,
    emg_channels: np.ndarray,
    channel_names: list[str],
    camera_samples: list[CameraSample],
    output_directory: Path,
    session_id: str,
    config: DatasetConfig = DatasetConfig(),
) -> BuildSummary:
    """Detect both waves, align at their ends, and save aligned/model datasets."""
    if not camera_samples:
        raise ValueError("camera recording has no recognition results")
    if len(emg_time_s) != len(emg_channels) or len(emg_time_s) != len(emg_sample_ids):
        raise ValueError("EMG arrays must have the same row count")

    camera_samples = sorted(camera_samples, key=lambda item: item.time_s)
    camera_time = np.asarray([sample.time_s for sample in camera_samples])
    emg_wave, camera_wave = detect_synchronization_events(
        emg_time_s=emg_time_s,
        emg_channels=emg_channels,
        channel_names=channel_names,
        camera_samples=camera_samples,
        config=config,
    )
    emg_cut = emg_wave.end_s + config.settle_after_wave_s
    camera_cut = camera_wave.end_s + config.settle_after_wave_s

    emg_keep = emg_time_s >= emg_cut
    camera_keep = camera_time >= camera_cut
    if not emg_keep.any() or not camera_keep.any():
        raise ValueError("no data remains after trimming the synchronization wave")
    aligned_emg_time = np.asarray(emg_time_s[emg_keep] - emg_cut, dtype=float)
    aligned_channels = np.asarray(emg_channels[emg_keep], dtype=float)
    aligned_sample_ids = np.asarray(emg_sample_ids[emg_keep])
    kept_camera = [sample for sample, keep in zip(camera_samples, camera_keep) if keep]
    aligned_camera_time = np.asarray([sample.time_s - camera_cut for sample in kept_camera])

    common_duration = min(float(aligned_emg_time[-1]), float(aligned_camera_time[-1]))
    duration_keep = aligned_emg_time <= common_duration
    aligned_emg_time = aligned_emg_time[duration_keep]
    aligned_channels = aligned_channels[duration_keep]
    aligned_sample_ids = aligned_sample_ids[duration_keep]
    if len(aligned_emg_time) < 2:
        raise ValueError("overlap after synchronization is too short")

    nearest = _nearest_camera_indices(aligned_emg_time, aligned_camera_time)
    camera_age = np.abs(aligned_emg_time - aligned_camera_time[nearest])
    row_labels = np.full(len(aligned_emg_time), -1, dtype=np.int64)
    gestures: list[str] = []
    scores = np.full(len(aligned_emg_time), np.nan)
    detected = np.zeros(len(aligned_emg_time), dtype=np.int8)
    for row_index, camera_index in enumerate(nearest):
        sample = kept_camera[int(camera_index)]
        valid_age = camera_age[row_index] <= config.maximum_camera_age_s
        valid_score = (
            sample.gesture_score is not None
            and sample.gesture_score >= config.ground_truth_confidence
        )
        gesture = sample.gesture if valid_age else "UNLABELED"
        gestures.append(gesture)
        detected[row_index] = int(sample.hand_detected and valid_age)
        if sample.gesture_score is not None and valid_age:
            scores[row_index] = sample.gesture_score
        if valid_age and valid_score and sample.hand_detected and sample.gesture in STATE_LABELS:
            row_labels[row_index] = STATE_LABELS[sample.gesture]

    output_directory.mkdir(parents=True, exist_ok=True)
    aligned_csv = output_directory / "aligned_samples.csv"
    if aligned_csv.exists():
        raise FileExistsError(f"dataset output already exists: {aligned_csv}")
    with aligned_csv.open("x", newline="", encoding="utf-8") as destination:
        writer = csv.writer(destination)
        writer.writerow(
            [
                "session_id",
                "sample_index",
                "time_s",
                "sample_id",
                *channel_names,
                "gesture",
                "label_id",
                "gesture_score",
                "hand_detected",
                "camera_time_s",
                "camera_age_s",
            ]
        )
        for index in range(len(aligned_emg_time)):
            writer.writerow(
                [
                    session_id,
                    index,
                    f"{aligned_emg_time[index]:.6f}",
                    int(aligned_sample_ids[index]),
                    *[f"{value:.12g}" for value in aligned_channels[index]],
                    gestures[index],
                    int(row_labels[index]),
                    "" if np.isnan(scores[index]) else f"{scores[index]:.6f}",
                    int(detected[index]),
                    f"{aligned_camera_time[nearest[index]]:.6f}",
                    f"{camera_age[index]:.6f}",
                ]
            )

    state_x, state_y, state_end = _build_state_windows(
        aligned_channels, row_labels, aligned_emg_time, config
    )
    np.savez_compressed(
        output_directory / "state_windows.npz",
        X=state_x,
        y=state_y,
        end_time_s=state_end,
        session_id=np.asarray([session_id] * len(state_y)),
        channel_names=np.asarray(channel_names),
        label_names=np.asarray(["OPEN", "FIST"]),
        sample_rate=np.asarray(config.sample_rate),
    )

    intent_x, intent_y, intent_end, time_to_event, transitions = _build_intent_windows(
        aligned_channels, row_labels, aligned_emg_time, config
    )
    np.savez_compressed(
        output_directory / "intent_windows.npz",
        X=intent_x,
        y=intent_y,
        end_time_s=intent_end,
        time_to_transition_s=time_to_event,
        session_id=np.asarray([session_id] * len(intent_y)),
        channel_names=np.asarray(channel_names),
        label_names=np.asarray(["NONE", "OPEN_SOON", "FIST_SOON"]),
        sample_rate=np.asarray(config.sample_rate),
    )

    summary = BuildSummary(
        emg_wave=emg_wave,
        camera_wave=camera_wave,
        emg_cut_s=emg_cut,
        camera_cut_s=camera_cut,
        common_duration_s=common_duration,
        aligned_rows=len(aligned_emg_time),
        labeled_rows=int(np.count_nonzero(row_labels >= 0)),
        state_windows=len(state_y),
        intent_windows=len(intent_y),
        transition_count=len(transitions),
    )
    metadata = {
        "session_id": session_id,
        "state_labels": STATE_LABELS,
        "intent_labels": INTENT_LABELS,
        "config": asdict(config),
        "summary": asdict(summary),
        "transitions": [
            {"time_s": time_value, "target": "OPEN" if label == 0 else "FIST"}
            for time_value, label in transitions
        ],
        "notes": [
            "X is raw EMG; fit filtering/scaling on training subjects only to avoid leakage.",
            "Split train/validation/test by subject or session, never by individual windows.",
            "label_id=-1 and gesture OTHER/UNLABELED must not train the state classifier.",
        ],
    }
    with (output_directory / "metadata.json").open("x", encoding="utf-8") as destination:
        json.dump(metadata, destination, indent=2, ensure_ascii=False)
        destination.write("\n")
    return summary


def _load_emg_with_ids(path: Path) -> tuple[np.ndarray, np.ndarray, np.ndarray, list[str]]:
    times, channels, names = read_emg_csv(path)
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        ids = [int(row["sample_id"]) if row.get("sample_id") else index for index, row in enumerate(reader)]
    return times, np.asarray(ids), channels, names


def _update_capture_synchronization(
    output_directory: Path,
    *,
    status: str,
    succeeded: bool,
    error: str | None,
    summary: BuildSummary | None = None,
) -> None:
    """Update capture.json when rebuilding directly inside a recorded session."""
    capture_path = output_directory / "capture.json"
    if not capture_path.is_file():
        return
    with capture_path.open(encoding="utf-8") as source:
        capture = json.load(source)
    capture["synchronization"] = {
        "status": status,
        "succeeded": succeeded,
        "error": error,
        "summary": None if summary is None else asdict(summary),
    }
    with capture_path.open("w", encoding="utf-8") as destination:
        json.dump(capture, destination, indent=2, ensure_ascii=False)
        destination.write("\n")


def main() -> int:
    parser = argparse.ArgumentParser(description="Align existing raw EMG/camera CSV files.")
    parser.add_argument("--emg-csv", type=Path, required=True)
    parser.add_argument("--camera-csv", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--session-id")
    parser.add_argument("--search-seconds", type=float, default=10.0)
    parser.add_argument("--settle-seconds", type=float, default=0.20)
    parser.add_argument("--emg-wave-z", type=float, default=7.0)
    parser.add_argument("--camera-wave-speed", type=float, default=0.40)
    args = parser.parse_args()
    try:
        times, ids, channels, names = _load_emg_with_ids(args.emg_csv)
        camera_samples = read_camera_samples(args.camera_csv)
        config = DatasetConfig(
            search_seconds=args.search_seconds,
            settle_after_wave_s=args.settle_seconds,
            emg_wave_high_z=args.emg_wave_z,
            camera_wave_minimum_speed=args.camera_wave_speed,
        )
        summary = build_dataset(
            emg_time_s=times,
            emg_sample_ids=ids,
            emg_channels=channels,
            channel_names=names,
            camera_samples=camera_samples,
            output_directory=args.output,
            session_id=args.session_id or args.output.name,
            config=config,
        )
    except (OSError, ValueError, RuntimeError) as error:
        if not (args.output / "metadata.json").exists():
            try:
                _update_capture_synchronization(
                    args.output,
                    status="failed",
                    succeeded=False,
                    error=str(error),
                )
            except (OSError, ValueError, TypeError, json.JSONDecodeError):
                pass
        parser.exit(1, f"Dataset build failed: {error}\n")
    _update_capture_synchronization(
        args.output,
        status="succeeded",
        succeeded=True,
        error=None,
        summary=summary,
    )
    print(json.dumps(asdict(summary), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
