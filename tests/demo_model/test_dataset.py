from __future__ import annotations

from pathlib import Path
import csv
import tempfile
import unittest

import numpy as np

from demo_model.dataset import (
    BACKGROUND,
    RISING,
    build_session_dataset,
    build_windows,
    classify_window,
    extract_feature_batch,
    extract_features,
    is_walking_session,
    window_is_counter_continuous,
    window_overlaps_invalid_transition,
)
from demo_model.labels import LabelResult
from demo_model.preprocessing import (
    BASELINE_SAMPLES,
    WINDOW_SAMPLES,
    window_samples_for_seconds,
)


SAMPLE_PERIOD_NS = 4_000_000


class DatasetTests(unittest.TestCase):
    def test_model_input_uses_one_second_of_exg(self):
        self.assertEqual(WINDOW_SAMPLES, 250)

    def test_batched_features_match_scalar_features(self):
        rng = np.random.default_rng(19)
        for window_samples in (125, 250):
            with self.subTest(window_samples=window_samples):
                windows = rng.normal(size=(7, 4, window_samples))
                expected = np.stack([
                    extract_features(window, window_samples=window_samples)
                    for window in windows
                ])

                actual = extract_feature_batch(
                    windows,
                    window_samples=window_samples,
                )

                np.testing.assert_allclose(actual, expected, rtol=1e-12, atol=1e-12)

    def test_build_windows_supports_125_and_250_samples(self):
        self.assertEqual(window_samples_for_seconds(0.5), 125)
        self.assertEqual(window_samples_for_seconds(1.0), 250)
        for window_samples in (125, 250):
            with self.subTest(window_samples=window_samples):
                sample_count = BASELINE_SAMPLES + window_samples + 15
                timestamps = np.arange(sample_count, dtype=np.int64) * SAMPLE_PERIOD_NS
                counters = np.arange(sample_count) % 250 + 1
                filtered = np.zeros((4, sample_count), dtype=np.float64)

                dataset = build_windows(
                    timestamps,
                    counters,
                    filtered,
                    LabelResult((), (), (), (), ()),
                    session_id="dual-window",
                    window_samples=window_samples,
                )

                self.assertEqual(dataset.windows.shape, (4, 4, window_samples))
                self.assertEqual(dataset.features.shape, (4, 48))
                self.assertEqual(
                    extract_features(
                        dataset.windows[0],
                        window_samples=window_samples,
                    ).shape,
                    (48,),
                )

    def test_prediction_target_is_open_at_now_and_closed_at_100_ms(self):
        now = 10_000_000_000
        self.assertEqual(classify_window(now, (now,)), BACKGROUND)
        self.assertEqual(classify_window(now, (now + 1,)), RISING)
        self.assertEqual(classify_window(now, (now + 100_000_000,)), RISING)
        self.assertEqual(classify_window(now, (now + 100_000_001,)), BACKGROUND)

    def test_counter_wrap_is_valid_but_gap_is_not(self):
        self.assertTrue(window_is_counter_continuous(np.array([249, 250, 1, 2])))
        self.assertFalse(window_is_counter_continuous(np.array([249, 250, 2, 3])))

    def test_invalid_transition_overlap_includes_input_and_target_horizon(self):
        invalid = ((10_000, 20_000),)
        self.assertTrue(window_overlaps_invalid_transition(5_000, 9_000, invalid))
        self.assertTrue(window_overlaps_invalid_transition(20_000, 21_000, invalid))
        self.assertFalse(window_overlaps_invalid_transition(20_001, 21_000, invalid))

    def test_clean_stream_builds_48_feature_background_windows(self):
        sample_count = BASELINE_SAMPLES + WINDOW_SAMPLES + 15
        timestamps = np.arange(sample_count, dtype=np.int64) * SAMPLE_PERIOD_NS
        counters = np.arange(sample_count) % 250 + 1
        phase = np.arange(sample_count) / 250.0
        filtered = np.vstack([
            np.sin(2 * np.pi * frequency * phase) * 0.001
            for frequency in (10.0, 20.0, 30.0, 40.0)
        ])
        labels = LabelResult((), (), (), (), ())

        dataset = build_windows(
            timestamps,
            counters,
            filtered,
            labels,
            session_id="clean",
        )

        self.assertEqual(dataset.windows.shape, (4, 4, WINDOW_SAMPLES))
        self.assertEqual(dataset.features.shape, (4, 48))
        np.testing.assert_array_equal(dataset.labels, np.full(4, BACKGROUND))
        self.assertEqual(dataset.session_ids, ("clean",) * 4)
        self.assertEqual(extract_features(dataset.windows[0]).shape, (48,))

    def test_walking_directory_is_manual_background(self):
        self.assertTrue(is_walking_session(Path("20261007_041641_1(walking)")))
        self.assertFalse(is_walking_session(Path("20261007_040658_1")))

    def test_posture_change_at_window_end_excludes_that_window(self):
        sample_count = BASELINE_SAMPLES + WINDOW_SAMPLES + 15
        timestamps = np.arange(sample_count, dtype=np.int64) * SAMPLE_PERIOD_NS
        counters = np.arange(sample_count) % 250 + 1
        filtered = np.zeros((4, sample_count), dtype=np.float64)
        first_endpoint = BASELINE_SAMPLES + WINDOW_SAMPLES - 2
        labels = LabelResult(
            (),
            (),
            (),
            (int(timestamps[first_endpoint]),),
            (),
        )

        dataset = build_windows(
            timestamps,
            counters,
            filtered,
            labels,
            session_id="pose-change",
        )

        self.assertEqual(len(dataset.labels), 0)
        self.assertEqual(dataset.excluded_posture_windows, 4)

    def test_walking_session_builds_without_pose_csv_and_stays_background(self):
        sample_count = BASELINE_SAMPLES + WINDOW_SAMPLES
        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / "capture(walking)"
            exg = session / "exg"
            exg.mkdir(parents=True)
            with (exg / "samples.csv").open("w", newline="", encoding="utf-8") as output:
                writer = csv.writer(output)
                writer.writerow(["timestamp_ns", "sensor_tick", "counter", "CH1", "CH2", "CH3", "CH4"])
                for index in range(sample_count):
                    writer.writerow([
                        index * SAMPLE_PERIOD_NS,
                        index,
                        index % 250 + 1,
                        0.001,
                        0.002,
                        0.003,
                        0.004,
                    ])
            result = build_session_dataset(session)

        self.assertEqual(result.label_result.rise_timestamps_ns, ())
        np.testing.assert_array_equal(result.dataset.labels, [BACKGROUND])


if __name__ == "__main__":
    unittest.main()
