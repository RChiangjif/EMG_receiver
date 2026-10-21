from __future__ import annotations

import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
from typing import Any

import numpy as np

from demo_model.labels import apply_label_deletions, derive_rise_labels, observation_from_row
from emg_receiver.body_labels import DEFAULT_LABEL_MODE, LABEL_MODES, session_label_mode
from emg_receiver.plugins.builtin.baseline.streaming import BaselineClassifier, SAMPLE_RATE
from emg_receiver.web.waveform_stream import LivePreviewFilter


FINAL_STATES = {"completed", "interrupted"}


def _number(value: str) -> int | float | str | None:
    if value == "":
        return None
    try:
        return int(value)
    except ValueError:
        try:
            return float(value)
        except ValueError:
            return value


def _read_rows(path: Path) -> list[dict[str, Any]]:
    with path.open(newline="", encoding="utf-8") as source:
        return [
            {key: _number(value) for key, value in row.items()}
            for row in csv.DictReader(source)
        ]


def _landmarks(row: dict[str, str], prefix: str) -> list[dict[str, float | None]]:
    result = []
    for index in range(33):
        x = row.get(f"{prefix}_{index}_x")
        if x in (None, ""):
            return []
        result.append({
            component: float(row[f"{prefix}_{index}_{component}"])
            if row.get(f"{prefix}_{index}_{component}") not in (None, "")
            else None
            for component in ("x", "y", "z", "visibility", "presence")
        })
    return result


class ReviewService:
    """Access finalized recordings and their editable display names."""

    def __init__(self, sessions_root: str | Path) -> None:
        self.sessions_root = Path(sessions_root)
        self._root = self.sessions_root.resolve()
        self._video_lock = threading.Lock()
        self._session_edit_lock = threading.Lock()

    @staticmethod
    def _file(directory: Path, *parts: str, required: bool = True) -> Path | None:
        candidate = directory.joinpath(*parts)
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            if required:
                raise KeyError(candidate)
            return None
        if not resolved.is_file() or not resolved.is_relative_to(directory):
            if required:
                raise KeyError(candidate)
            return None
        return resolved

    def _session(self, session_key: str) -> tuple[Path, dict[str, Any]]:
        key_path = Path(session_key)
        if (
            not session_key
            or session_key in {".", ".."}
            or len(key_path.parts) != 1
            or key_path.name != session_key
        ):
            raise KeyError(session_key)
        candidate = self._root / session_key
        if candidate.is_symlink():
            raise KeyError(session_key)
        try:
            directory = candidate.resolve(strict=True)
        except OSError as error:
            raise KeyError(session_key) from error
        if not directory.is_dir() or directory.parent != self._root:
            raise KeyError(session_key)
        manifest_path = self._file(directory, "session.json")
        self._file(directory, "camera", "video.mp4")
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError) as error:
            raise KeyError(session_key) from error
        if not isinstance(manifest, dict) or manifest.get("state") not in FINAL_STATES:
            raise KeyError(session_key)
        try:
            int(manifest["started_epoch_ns"])
        except (KeyError, TypeError, ValueError) as error:
            raise KeyError(session_key) from error
        return directory, manifest

    def list_sessions(self) -> list[dict[str, Any]]:
        if not self.sessions_root.is_dir():
            return []
        sessions = []
        for directory in self.sessions_root.iterdir():
            if not directory.is_dir():
                continue
            try:
                _path, manifest = self._session(directory.name)
            except KeyError:
                continue
            sessions.append({
                "session_key": directory.name,
                "display_name": manifest.get("display_name", directory.name),
                "state": manifest["state"],
                "started_epoch_ns": int(manifest.get("started_epoch_ns", 0)),
                "stopped_epoch_ns": manifest.get("stopped_epoch_ns"),
                "started_time": manifest.get("started_time"),
            })
        return sorted(sessions, key=lambda item: item["started_epoch_ns"], reverse=True)

    def rename_session(self, session_key: str, display_name: str) -> dict[str, str]:
        display_name = display_name.strip()
        if not display_name:
            raise ValueError("Session 名稱不能為空白。")
        if display_name in {".", ".."} or any(separator in display_name for separator in ("/", "\\")):
            raise ValueError("Session 名稱必須是單一資料夾名稱，不能包含路徑分隔符號。")
        with self._session_edit_lock, self._video_lock:
            directory, manifest = self._session(session_key)
            destination = directory.with_name(display_name)
            if destination != directory:
                if destination.is_symlink() or (destination.exists() and not destination.samefile(directory)):
                    raise ValueError("已有同名 Session 資料夾，請使用其他名稱。")
                directory = directory.rename(destination)
            manifest["display_name"] = display_name
            self._write_json(directory / "session.json", manifest)
        return {"session_key": directory.name, "display_name": display_name}

    def delete_session(self, session_key: str) -> dict[str, str]:
        with self._session_edit_lock, self._video_lock:
            directory, _manifest = self._session(session_key)
            shutil.rmtree(directory)
        return {"session_key": session_key}

    @staticmethod
    def _write_json(path: Path, payload: dict) -> None:
        descriptor, temporary_name = tempfile.mkstemp(dir=path.parent, prefix=".session_edit_", suffix=".tmp")
        temporary_path = Path(temporary_name)
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as output:
                json.dump(payload, output, ensure_ascii=False, indent=2)
                output.write("\n")
            os.replace(temporary_path, path)
        finally:
            temporary_path.unlink(missing_ok=True)

    def video_path(self, session_key: str) -> Path:
        directory, _manifest = self._session(session_key)
        return self._file(directory, "camera", "video.mp4")

    def playable_video_path(self, session_key: str) -> Path:
        from imageio_ffmpeg import get_ffmpeg_exe

        directory, _manifest = self._session(session_key)
        original = self._file(directory, "camera", "video.mp4")
        with self._video_lock:
            cached = self._file(directory, "camera", "video_review_h264.mp4", required=False)
            if cached is not None and cached.stat().st_mtime_ns >= original.stat().st_mtime_ns:
                return cached
            with tempfile.NamedTemporaryFile(
                dir=original.parent, prefix=".video_review_", suffix=".mp4", delete=False,
            ) as temporary:
                temporary_path = Path(temporary.name)
            try:
                subprocess.run([
                    get_ffmpeg_exe(), "-nostdin", "-hide_banner", "-loglevel", "error",
                    "-y", "-i", str(original), "-map", "0:v:0", "-an",
                    "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
                    "-pix_fmt", "yuv420p", "-movflags", "+faststart",
                    str(temporary_path),
                ], check=True)
                output = original.with_name("video_review_h264.mp4")
                os.replace(temporary_path, output)
                return output
            finally:
                temporary_path.unlink(missing_ok=True)

    def session_path(self, session_key: str) -> Path:
        directory, _manifest = self._session(session_key)
        return directory

    def load_baseline(self, session_key: str) -> list[dict[str, Any]]:
        directory, _manifest = self._session(session_key)
        predictions = self._file(directory, "plugins", "baseline", "predictions.csv", required=False)
        if predictions is not None:
            return _read_rows(predictions)
        rows = _read_rows(self._file(directory, "exg", "samples.csv"))
        if not rows:
            return []
        preview_filter = LivePreviewFilter(
            sample_rate=SAMPLE_RATE, channel_count=2, low_hz=4.0, high_hz=40.0,
        )
        classifier = BaselineClassifier()
        counters = np.asarray([row["counter"] for row in rows])
        channels = np.asarray([[row[channel] for row in rows] for channel in ("CH2", "CH3")])
        starts = [0, *(np.flatnonzero(counters[1:] != counters[:-1] % SAMPLE_RATE + 1) + 1).tolist()]
        results = []
        for start, stop in zip(starts, starts[1:] + [len(rows)]):
            preview_filter.reset()
            classifier.reset()
            filtered = preview_filter.process(channels[:, start:stop])
            for index, sample in enumerate(filtered.T, start):
                prediction = classifier.push_sample(*sample)
                if prediction is not None:
                    results.append({
                        "timestamp_ns": int(rows[index]["timestamp_ns"]),
                        "sensor_tick": int(rows[index]["sensor_tick"]),
                        **prediction,
                    })
        return results

    @staticmethod
    def _camera_frames(frames_path: Path) -> list[dict[str, int]]:
        return [
            {"frame_id": int(row["frame_id"]), "timestamp_ns": int(row["timestamp_ns"])}
            for row in _read_rows(frames_path)
        ]

    def _body_timeline(self, directory: Path, label_mode: str = DEFAULT_LABEL_MODE):
        body_timeline = []
        observations = ()
        body_path = self._file(
            directory, "plugins", "mediapipe_body_state", "predictions.csv", required=False,
        )
        if body_path is not None:
            with body_path.open(newline="", encoding="utf-8") as source:
                body_rows = list(csv.DictReader(source))
            observations = tuple(observation_from_row(row, label_mode) for row in body_rows)
            for row, observation in zip(body_rows, observations):
                body_timeline.append({
                    "frame_id": int(row["frame_id"]),
                    "timestamp_ns": observation.timestamp_ns,
                    "state": observation.state,
                    "knee_angle": observation.knee_angle,
                    "hip_angle": observation.hip_angle,
                    "pose_landmarks": _landmarks(row, "pose"),
                    "pose_world_landmarks": _landmarks(row, "world"),
                })
        return body_timeline, observations

    def load_camera_session(self, session_key: str) -> dict[str, Any]:
        directory, manifest = self._session(session_key)
        frames_path = self._file(directory, "camera", "frames.csv")
        body_timeline, _observations = self._body_timeline(directory, session_label_mode(manifest))
        return {
            "session_key": session_key,
            "display_name": manifest.get("display_name", session_key),
            "camera_frames": self._camera_frames(frames_path),
            "body_timeline": body_timeline,
        }

    def load_session(
        self,
        session_key: str,
        *,
        low_hz: float = 0.5,
        high_hz: float = 40.0,
    ) -> dict[str, Any]:
        directory, manifest = self._session(session_key)
        try:
            exg_path = self._file(directory, "exg", "samples.csv")
            frames_path = self._file(directory, "camera", "frames.csv")
        except KeyError as error:
            raise ValueError("session is missing recorded EXG or camera timestamps")

        exg = []
        for row in _read_rows(exg_path):
            exg.append({
                "timestamp_ns": int(row["timestamp_ns"]),
                "counter": int(row["counter"]),
                **{channel: float(row[channel]) for channel in ("CH1", "CH2", "CH3", "CH4")},
            })
        display_filter = {"low_hz": float(low_hz), "high_hz": float(high_hz)}
        if exg:
            preview_filter = LivePreviewFilter(
                sample_rate=250,
                channel_count=4,
                low_hz=display_filter["low_hz"],
                high_hz=display_filter["high_hz"],
            )
            raw_channels = np.asarray([
                [row[f"CH{channel}"] for row in exg]
                for channel in range(1, 5)
            ])
            filtered_channels = preview_filter.process(raw_channels)
            for index, row in enumerate(exg):
                for channel in range(1, 5):
                    row[f"display_CH{channel}"] = float(filtered_channels[channel - 1, index])
        camera_frames = self._camera_frames(frames_path)
        label_mode = session_label_mode(manifest)
        body_timeline, observations = self._body_timeline(directory, label_mode)
        labels = apply_label_deletions(derive_rise_labels(observations, label_mode), manifest)

        plugin_timelines: dict[str, list[dict[str, Any]]] = {}
        plugins_root = directory / "plugins"
        if plugins_root.is_dir() and not plugins_root.is_symlink():
            for plugin in plugins_root.iterdir():
                if plugin.is_symlink() or not plugin.is_dir() or plugin.name == "mediapipe_body_state":
                    continue
                predictions = self._file(directory, "plugins", plugin.name, "predictions_20hz.csv", required=False)
                if predictions is None:
                    predictions = self._file(directory, "plugins", plugin.name, "predictions.csv", required=False)
                if predictions is not None:
                    plugin_timelines[plugin.name] = _read_rows(predictions)

        return {
            "session_key": session_key,
            "display_name": manifest.get("display_name", session_key),
            "state": manifest["state"],
            "started_epoch_ns": int(manifest.get("started_epoch_ns", 0)),
            "stopped_epoch_ns": manifest.get("stopped_epoch_ns"),
            "display_filter": display_filter,
            "label_mode": label_mode,
            "label_description": LABEL_MODES[label_mode]["description"],
            "state_label": LABEL_MODES[label_mode]["state_label"],
            "event_label": LABEL_MODES[label_mode]["event_label"],
            "exg": exg,
            "camera_frames": camera_frames,
            "body_timeline": body_timeline,
            "rise_timestamps_ns": list(labels.rise_timestamps_ns),
            "plugin_timelines": plugin_timelines,
        }
