import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from emg_receiver.plugins.base import PluginContext
from emg_receiver.plugins.builtin.camera.plugin import CameraFrame
from emg_receiver.plugins.builtin.mediapipe_body_state.plugin import (
    BodyStateObservation,
    MediaPipeBodyStatePlugin,
)
from emg_receiver.recording.sit_to_stand import SitToStandDetector
from emg_receiver.runtime.event_bus import EventBus


EPOCH_NS = 1_791_318_000_000_000_000
SECOND_NS = 1_000_000_000


class SitToStandDetectorTests(unittest.TestCase):
    def test_lookback_includes_exactly_700_ms_and_uses_earliest_minimum(self):
        detector = SitToStandDetector()
        timestamps = []
        for offset_ns, state, angle in (
            (0, "SITTING", 1.0),
            (299_999_999, "SITTING", 2.0),
            (300_000_000, "SITTING", 60.0),
            (500_000_000, "SITTING", 60.0),
            (SECOND_NS, "STANDING", 100.0),
            (1_100_000_000, "STANDING", 90.0),
        ):
            onset_ns = detector.observe(EPOCH_NS + offset_ns, state, angle)
            if onset_ns is not None:
                timestamps.append(onset_ns)

        self.assertEqual(timestamps, [EPOCH_NS + 300_000_000])

    def test_transition_frame_can_be_the_minimum_without_duration_filter(self):
        detector = SitToStandDetector()
        self.assertIsNone(detector.observe(EPOCH_NS, "SITTING", 90.0))
        self.assertEqual(
            detector.observe(EPOCH_NS + 100_000_000, "STANDING", 60.0),
            EPOCH_NS + 100_000_000,
        )

    def test_unknown_breaks_transition_and_missing_angles_are_not_candidates(self):
        detector = SitToStandDetector()
        for offset_ns, state, angle in (
            (0, "SITTING", 1.0),
            (100_000_000, "UNKNOWN", None),
            (200_000_000, "STANDING", 180.0),
            (SECOND_NS, "SITTING", None),
            (1_100_000_000, "STANDING", None),
        ):
            self.assertIsNone(detector.observe(EPOCH_NS + offset_ns, state, angle))


class SitToStandRecordingTests(unittest.IsolatedAsyncioTestCase):
    async def test_session_csv_uses_only_recorded_frames_and_resets_next_session(self):
        plugin = MediaPipeBodyStatePlugin(
            recognizer_factory=lambda _settings: SimpleNamespace(close=lambda: None)
        )
        await plugin.start(PluginContext("mediapipe_body_state", EventBus()))
        try:
            with tempfile.TemporaryDirectory() as directory:
                session = SimpleNamespace(
                    directory=Path(directory) / "first",
                    recording_started_perf_ns=10 * SECOND_NS,
                    recording_stopped_perf_ns=11_600_000_000,
                )
                await plugin.on_session_start(session)
                for frame_id, (offset_ns, state, angle) in enumerate((
                    (9_900_000_000, "SITTING", 1.0),
                    (10_000_000_000, "STANDING", 180.0),
                    (10_200_000_000, "SITTING", 80.0),
                    (10_400_000_000, "SITTING", 60.0),
                    (10_900_000_000, "STANDING", 100.0),
                    (11_000_000_000, "SITTING", 50.0),
                    (11_500_000_000, "STANDING", 80.0),
                    (11_600_000_000, "SITTING", 30.0),
                    (11_700_000_000, "STANDING", 20.0),
                )):
                    plugin._emit_observation(
                        CameraFrame(frame_id, offset_ns, EPOCH_NS + offset_ns, None),
                        BodyStateObservation(frame_id, 0, state=state, hip_angle=angle),
                    )
                await plugin.on_session_stop(session)

                path = session.directory / "sit_to_stand.csv"
                with path.open(newline="", encoding="utf-8") as source:
                    self.assertEqual(list(csv.DictReader(source)), [
                        {"timestamp_ns": str(EPOCH_NS + 10_400_000_000)},
                        {"timestamp_ns": str(EPOCH_NS + 11_000_000_000)},
                    ])
                summary_path = session.directory / "plugins/mediapipe_body_state/summary.json"
                self.assertEqual(
                    json.loads(summary_path.read_text(encoding="utf-8")),
                    {"sit_to_stand_count": 2},
                )
                self.assertFalse(path.with_suffix(".csv.tmp").exists())

                session = SimpleNamespace(
                    directory=Path(directory) / "second",
                    recording_started_perf_ns=12 * SECOND_NS,
                    recording_stopped_perf_ns=None,
                )
                await plugin.on_session_start(session)
                plugin._emit_observation(
                    CameraFrame(10, 12 * SECOND_NS, EPOCH_NS + 12 * SECOND_NS, None),
                    BodyStateObservation(10, 0, state="STANDING", hip_angle=180.0),
                )
                await plugin.on_session_stop(session)
                self.assertEqual(
                    (session.directory / "sit_to_stand.csv").read_text(encoding="utf-8"),
                    "timestamp_ns\n",
                )
        finally:
            await plugin.stop()
