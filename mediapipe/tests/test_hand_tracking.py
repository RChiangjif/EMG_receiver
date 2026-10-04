import json
import sys
import tempfile
import unittest
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hand_tracking
from mediapipe_recognizer import HandObservation


class SessionRecordingTests(unittest.TestCase):
    def test_newest_recording_session_is_selected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            older = root / "261004_1"
            newer = root / "261004_2"
            stopped = root / "261004_3"
            for path, state, start in (
                (older, "recording", 100),
                (newer, "recording", 200),
                (stopped, "stopped", 300),
            ):
                path.mkdir()
                (path / "session.json").write_text(
                    json.dumps({
                        "state": state,
                        "start_epoch_ns": start,
                    }),
                    encoding="utf-8",
                )

            selected = hand_tracking.find_recording_session(root)

            self.assertIsNotNone(selected)
            self.assertEqual(selected[0], newer)

    def test_observations_are_clipped_and_rebased_to_video_start(self):
        observations = [
            HandObservation(time_s=1.0),
            HandObservation(time_s=2.0, gesture="OPEN"),
            HandObservation(time_s=3.0, gesture="FIST"),
            HandObservation(time_s=4.0),
        ]

        selected = hand_tracking.observations_for_interval(
            observations,
            2.0,
            3.0,
        )

        self.assertEqual([item.time_s for item in selected], [0.0, 1.0])
        self.assertEqual([item.gesture for item in selected], ["OPEN", "FIST"])

    def test_camera_timing_includes_recording_end_time(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "camera_recordingTime.txt"
            hand_tracking.write_camera_timing(
                output,
                session_state={
                    "start_epoch_ns": 1_000_000_000,
                    "stop_epoch_ns": 2_000_000_000,
                },
                camera_start_epoch_ns=1_100_000_000,
                camera_stop_epoch_ns=2_100_000_000,
                frame_count=30,
                video_fps=30.0,
            )

            timing_text = output.read_text(encoding="utf-8")

            self.assertIn("Camera recording end epoch ns: 2100000000", timing_text)
            self.assertIn("Video frames: 30", timing_text)

    def test_camera_session_writes_video_csv_and_timing_files(self):
        with tempfile.TemporaryDirectory() as directory:
            session_directory = Path(directory) / "261004_1"
            session_directory.mkdir()
            recording_state = {
                "state": "recording",
                "start_epoch_ns": 1_000_000_000,
                "stop_epoch_ns": None,
            }
            (session_directory / "session.json").write_text(
                json.dumps(recording_state),
                encoding="utf-8",
            )
            recording = hand_tracking.start_camera_recording(
                session_directory,
                recording_state,
                source_start_time_s=2.0,
                frame_width=64,
                frame_height=48,
                video_fps=30.0,
            )
            recording.writer.write(np.zeros((48, 64, 3), dtype=np.uint8))
            recording.frame_timestamps_ns.append(1_100_000_000)
            recording.frame_count = 1
            recording.source_last_time_s = 2.0
            recording_state.update({
                "state": "stopped",
                "stop_epoch_ns": 2_000_000_000,
            })
            (session_directory / "session.json").write_text(
                json.dumps(recording_state),
                encoding="utf-8",
            )

            hand_tracking.finish_camera_recording(
                recording,
                observations=[],
            )

            self.assertGreater(
                (session_directory / hand_tracking.VIDEO_FILENAME).stat().st_size,
                0,
            )
            self.assertTrue(
                (session_directory / hand_tracking.CAMERA_CSV_FILENAME).exists()
            )
            self.assertTrue(
                (session_directory / hand_tracking.CAMERA_FRAMES_FILENAME).exists()
            )
            self.assertTrue(
                (session_directory / hand_tracking.CAMERA_TIMING_FILENAME).exists()
            )


if __name__ == "__main__":
    unittest.main()
