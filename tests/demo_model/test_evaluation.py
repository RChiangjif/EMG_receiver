from __future__ import annotations

import unittest

import numpy as np

from demo_model.evaluation import (
    PredictionSeries,
    ThresholdedPredictionSeries,
    aggregate_thresholded_score,
    detect_triggers,
    outer_holdouts,
    score_predictions,
    select_best_architecture,
    select_threshold,
)


class EvaluationTests(unittest.TestCase):
    def test_cooldown_and_future_event_matching_are_one_to_one(self):
        timestamps = np.asarray([0, 20_000_000, 1_000_000_000, 1_020_000_000])
        probabilities = np.asarray([0.9, 0.9, 0.9, 0.9])

        triggers = detect_triggers(timestamps, probabilities, threshold=0.5)
        score = score_predictions(triggers, (50_000_000, 1_050_000_000))

        np.testing.assert_array_equal(triggers, [0, 1_000_000_000])
        self.assertEqual((score.true_positive, score.false_positive, score.false_negative), (2, 0, 0))
        self.assertEqual(score.f1, 1.0)

    def test_threshold_selection_uses_only_supplied_training_series(self):
        training = [PredictionSeries(
            session_id="train",
            timestamps_ns=np.asarray([0, 1_000_000_000]),
            rising_probabilities=np.asarray([0.8, 0.2]),
            rise_timestamps_ns=(50_000_000,),
            duration_ns=1_000_000_000,
            is_walking=False,
        )]

        threshold = select_threshold(training)

        self.assertEqual(threshold, 0.8)

    def test_outer_fold_scores_preserve_each_training_selected_threshold(self):
        first = PredictionSeries(
            session_id="first",
            timestamps_ns=np.asarray([0]),
            rising_probabilities=np.asarray([0.75]),
            rise_timestamps_ns=(50_000_000,),
            duration_ns=100_000_000,
            is_walking=False,
        )
        second = PredictionSeries(
            session_id="second",
            timestamps_ns=np.asarray([0]),
            rising_probabilities=np.asarray([0.45]),
            rise_timestamps_ns=(50_000_000,),
            duration_ns=100_000_000,
            is_walking=False,
        )

        score = aggregate_thresholded_score((
            ThresholdedPredictionSeries(first, threshold=0.8),
            ThresholdedPredictionSeries(second, threshold=0.4),
        ))

        self.assertEqual(
            (score.true_positive, score.false_positive, score.false_negative),
            (1, 0, 1),
        )

    def test_each_session_is_held_out_exactly_once(self):
        folds = outer_holdouts(("a", "b", "walk"))

        self.assertEqual([fold.held_out_session_id for fold in folds], ["a", "b", "walk"])
        self.assertEqual(folds[0].training_session_ids, ("b", "walk"))
        self.assertNotIn("a", folds[0].training_session_ids)

    def test_best_architecture_ties_use_parameters_size_then_latency(self):
        metrics = {
            "cnn": {"event_f1": 0.8, "parameter_count": 900, "npz_bytes": 9000, "p95_ms": 0.2},
            "mlp": {"event_f1": 0.8, "parameter_count": 900, "npz_bytes": 8000, "p95_ms": 0.3},
            "logistic": {"event_f1": 0.7, "parameter_count": 98, "npz_bytes": 1000, "p95_ms": 0.1},
        }

        self.assertEqual(select_best_architecture(metrics), "mlp")


if __name__ == "__main__":
    unittest.main()
