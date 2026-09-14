import tempfile
import unittest
from pathlib import Path

import numpy as np

from camera_wave_detector import detect_camera_wave
from dataset_builder import CameraSample, build_dataset
from emg_capture import decode_packet, sample_id_step, zero_inactive_emg_inputs
from emg_waveform_view import EMGWaveformView
from emg_wave_detector import detect_emg_wave
from record_dataset import _add_gesture_transition_markers


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(17)
        self.emg_time = np.arange(0.0, 15.0, 1.0 / 250.0)
        self.emg = self.rng.normal(0.0, 2e-5, (len(self.emg_time), 4))
        wave = (self.emg_time >= 2.0) & (self.emg_time <= 3.3)
        self.emg[wave] += (
            0.001
            * np.sin(2 * np.pi * 43 * self.emg_time[wave])[:, None]
            * np.asarray([[1.0, 0.8, 0.5, 0.2]])
        )

        self.camera_time = np.arange(0.0, 15.0, 0.04)
        self.camera_x = 0.5 + self.rng.normal(0.0, 0.002, len(self.camera_time))
        self.camera_y = 0.5 + self.rng.normal(0.0, 0.002, len(self.camera_time))
        camera_wave = (self.camera_time >= 2.0) & (self.camera_time <= 3.3)
        self.camera_x[camera_wave] += 0.22 * np.sin(
            2 * np.pi * 2.2 * (self.camera_time[camera_wave] - 2.0)
        )

    def test_both_detectors_find_wave_end(self):
        emg_event = detect_emg_wave(self.emg_time, self.emg)
        camera_event = detect_camera_wave(
            self.camera_time,
            self.camera_x,
            self.camera_y,
            np.ones(len(self.camera_time), dtype=bool),
        )
        self.assertLess(emg_event.start_s, 2.1)
        self.assertGreater(emg_event.end_s, 3.2)
        self.assertLess(emg_event.end_s, 3.7)
        self.assertLess(camera_event.start_s, 2.1)
        self.assertGreaterEqual(camera_event.direction_changes, 2)
        self.assertLess(camera_event.end_s, 3.8)
        self.assertEqual(camera_event.detection_method, "landmark_motion")

    def test_camera_wave_falls_back_to_bracketed_tracking_dropout(self):
        times = np.arange(0.0, 5.0, 0.04)
        detected = np.ones(len(times), dtype=bool)
        detected[(times >= 0.40) & (times < 1.60)] = False
        x = np.full(len(times), 0.4)
        y = np.full(len(times), 0.5)
        event = detect_camera_wave(times, x, y, detected)
        self.assertEqual(event.detection_method, "visibility_dropout")
        self.assertAlmostEqual(event.start_s, 0.40)
        self.assertAlmostEqual(event.end_s, 1.60)

    def test_emg_detector_can_ignore_a_stronger_unmatched_startup_transient(self):
        times = np.arange(0.0, 10.0, 1.0 / 250.0)
        signal = self.rng.normal(0.0, 2e-5, (len(times), 1))
        startup = (times >= 0.2) & (times <= 0.7)
        matched = (times >= 5.5) & (times <= 6.8)
        signal[startup, 0] += 0.004 * np.sin(2 * np.pi * 43 * times[startup])
        signal[matched, 0] += 0.001 * np.sin(2 * np.pi * 43 * times[matched])
        event = detect_emg_wave(
            times,
            signal,
            high_z=1.5,
            low_z=0.75,
            minimum_duration_s=0.10,
            event_start_s=5.0,
            event_end_s=7.2,
        )
        self.assertGreater(event.start_s, 5.0)
        self.assertLess(event.end_s, 7.2)

    def test_ble_packet_decoder_preserves_ids_and_signed_values(self):
        packet = bytearray(232)
        packet[1] = 0xDE
        packet[-4] = 0xEF
        packet[-3] = 0xBE
        expected_raw = np.asarray([-123456, -1, 0, 1, 123456] + list(range(8)))
        offset = 20
        for channel in range(4):
            for sample, raw_value in enumerate(expected_raw + channel * 10):
                encoded = int(raw_value) % (16**6)
                position = offset + sample * 4
                packet[position : position + 4] = bytes(
                    [encoded & 0xFF, (encoded >> 8) & 0xFF, (encoded >> 16) & 0xFF, sample]
                )
            offset += 52
        channels, sample_ids = decode_packet(packet)
        scale = 4.5 / 24 / (2**23)
        np.testing.assert_array_equal(sample_ids, np.arange(13))
        np.testing.assert_allclose(channels[:, 0], expected_raw * scale)
        np.testing.assert_allclose(channels[:, 3], (expected_raw + 30) * scale)

    def test_sample_counter_wraps_from_250_to_1_without_a_fake_gap(self):
        self.assertEqual(sample_id_step(249, 250), 1)
        self.assertEqual(sample_id_step(250, 1), 1)
        self.assertEqual(sample_id_step(243, 203), 210)

    def test_inactive_emg_inputs_are_zeroed_without_changing_shape(self):
        channels = np.arange(12, dtype=float).reshape(3, 4) + 1.0
        masked = zero_inactive_emg_inputs(channels)
        self.assertEqual(masked.shape, channels.shape)
        np.testing.assert_array_equal(masked[:, 0], channels[:, 0])
        np.testing.assert_array_equal(masked[:, 1:], 0.0)
        self.assertFalse(np.shares_memory(masked, channels))

    def test_waveform_view_composes_enabled_channel_and_markers(self):
        view = EMGWaveformView(
            ("CH1", "CH2", "CH3", "CH4"),
            (True, False, False, False),
            width=640,
            height=360,
        )
        view.add_marker(1.0, "OPEN", view.MARKER_COLORS["open"])
        times = np.arange(0.0, 2.0, 1.0 / 250.0)
        channels = np.zeros((len(times), 4))
        channels[:, 0] = 0.0001 * np.sin(2 * np.pi * 30 * times)
        frame = view.compose_frame(times, channels, status="TEST")
        self.assertEqual(frame.shape, (360, 640, 3))
        self.assertGreater(np.count_nonzero(frame), 0)

    def test_gesture_markers_start_after_sync_and_only_mark_changes(self):
        class Observation:
            def __init__(self, time_s, gesture, score, detected=True):
                self.time_s = time_s
                self.gesture = gesture
                self.gesture_score = score
                self.hand_detected = detected

        view = EMGWaveformView(
            ("CH1", "CH2", "CH3", "CH4"),
            (True, False, False, False),
        )
        observations = [
            Observation(2.0, "OPEN", 0.99),  # Synchronization wave: ignored.
            Observation(10.1, "OPEN", 0.92),
            Observation(10.2, "OPEN", 0.95),
            Observation(10.3, "OTHER", None),
            Observation(10.4, "FIST", 0.40),  # Below threshold: ignored.
            Observation(10.5, "FIST", 0.91),
        ]
        cursor, last_gesture = _add_gesture_transition_markers(
            view,
            observations,
            start_index=0,
            last_valid_gesture=None,
            gesture_start_s=10.0,
            minimum_confidence=0.60,
        )
        self.assertEqual(cursor, len(observations))
        self.assertEqual(last_gesture, "FIST")
        self.assertEqual(
            [(marker.time_s, marker.label) for marker in view.markers],
            [(10.1, "OPEN"), (10.5, "FIST")],
        )

        observations.append(Observation(11.0, "OPEN", 0.93))
        cursor, last_gesture = _add_gesture_transition_markers(
            view,
            observations,
            start_index=cursor,
            last_valid_gesture=last_gesture,
            gesture_start_s=10.0,
            minimum_confidence=0.60,
        )
        self.assertEqual(cursor, len(observations))
        self.assertEqual(last_gesture, "OPEN")
        self.assertEqual(view.markers[-1].label, "OPEN")

    def test_builder_outputs_state_and_intent_windows(self):
        samples = []
        for index, time_s in enumerate(self.camera_time):
            gesture, score = "OTHER", None
            if 4.0 <= time_s < 7.0:
                gesture, score = "OPEN", 0.93
            elif 7.3 <= time_s < 10.0:
                gesture, score = "FIST", 0.92
            elif time_s >= 10.3:
                gesture, score = "OPEN", 0.94
            samples.append(
                CameraSample(
                    time_s=float(time_s),
                    gesture=gesture,
                    gesture_score=score,
                    hand_detected=True,
                    hand_x=float(self.camera_x[index]),
                    hand_y=float(self.camera_y[index]),
                )
            )

        with tempfile.TemporaryDirectory() as temporary_directory:
            output = Path(temporary_directory)
            summary = build_dataset(
                emg_time_s=self.emg_time,
                emg_sample_ids=np.arange(len(self.emg_time)) % 250 + 1,
                emg_channels=self.emg,
                channel_names=["CH1", "CH2", "CH3", "CH4"],
                camera_samples=samples,
                output_directory=output,
                session_id="synthetic",
            )
            state = np.load(output / "state_windows.npz")
            intent = np.load(output / "intent_windows.npz")
            self.assertEqual(state["X"].shape[1:], (50, 4))
            self.assertEqual(intent["X"].shape[1:], (250, 4))
            self.assertEqual(set(np.unique(state["y"])), {0, 1})
            self.assertEqual(set(np.unique(intent["y"])), {0, 1, 2})
            self.assertEqual(summary.transition_count, 2)
            self.assertTrue((output / "aligned_samples.csv").is_file())
            self.assertTrue((output / "metadata.json").is_file())


if __name__ == "__main__":
    unittest.main()
