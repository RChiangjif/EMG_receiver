from __future__ import annotations

import unittest

import numpy as np

from demo_model.preprocessing import (
    BASELINE_SAMPLES,
    CausalExgPreprocessor,
    preprocess_exg,
    trailing_median_center,
)


class CausalPreprocessingTests(unittest.TestCase):
    def test_vectorized_trailing_median_uses_only_complete_past_window(self):
        values = np.asarray([[1.0, 100.0, 3.0, 4.0, 9.0]])

        centered = trailing_median_center(values, window_samples=4)

        np.testing.assert_allclose(
            centered,
            [[np.nan, np.nan, np.nan, 0.5, 2.5]],
            equal_nan=True,
        )

    def test_future_samples_do_not_change_earlier_filtered_values(self):
        rng = np.random.default_rng(7)
        prefix = rng.normal(size=(4, BASELINE_SAMPLES + 30))
        future = rng.normal(loc=100.0, size=(4, 50))
        prefix_counters = np.arange(len(prefix.T)) % 250 + 1
        all_counters = np.arange(len(prefix.T) + len(future.T)) % 250 + 1

        prefix_result = preprocess_exg(prefix, prefix_counters)
        all_result = preprocess_exg(
            np.concatenate((prefix, future), axis=1),
            all_counters,
        )

        np.testing.assert_allclose(
            prefix_result[:, BASELINE_SAMPLES - 1 :],
            all_result[:, BASELINE_SAMPLES - 1 : len(prefix.T)],
            rtol=0.0,
            atol=1e-12,
        )

    def test_streaming_and_batch_preprocessing_match_across_counter_reset(self):
        rng = np.random.default_rng(11)
        values = rng.normal(scale=0.01, size=(4, BASELINE_SAMPLES + 40))
        counters = np.arange(values.shape[1]) % 250 + 1
        counters[BASELINE_SAMPLES + 10 :] = (
            np.arange(values.shape[1] - BASELINE_SAMPLES - 10) + 80
        ) % 250 + 1
        expected = preprocess_exg(values, counters)

        processor = CausalExgPreprocessor()
        actual = np.full_like(values, np.nan)
        for index in range(values.shape[1]):
            filtered = processor.push(values[:, index], int(counters[index]))
            if filtered is not None:
                actual[:, index] = filtered

        np.testing.assert_allclose(
            actual[:, BASELINE_SAMPLES - 1 :],
            expected[:, BASELINE_SAMPLES - 1 :],
            rtol=0.0,
            atol=1e-12,
        )


if __name__ == "__main__":
    unittest.main()
