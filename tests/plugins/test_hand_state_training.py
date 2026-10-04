import tempfile
import unittest
from pathlib import Path

import numpy as np

from emg_receiver.plugins.builtin.emg_hand_state.hand_model import (
    WINDOW_SAMPLES,
    HandStateModel,
    extract_features,
)
from emg_receiver.plugins.builtin.emg_hand_state.training import build_dataset, train


DATA = Path(__file__).resolve().parents[2] / "training_data" / "hand_state"


class HandStateTrainingTests(unittest.TestCase):
    def test_feature_shape_and_input_validation(self):
        time_s = np.arange(WINDOW_SAMPLES) / 250.0
        signal = 0.001 * np.sin(2 * np.pi * 30 * time_s)
        features = extract_features(signal)
        self.assertEqual(features.shape, (13,))
        self.assertTrue(np.all(np.isfinite(features)))
        with self.assertRaises(ValueError):
            extract_features(signal[:-1])

    def test_preserved_recordings_train_and_round_trip_model(self):
        dataset = build_dataset([DATA / "paper.csv"], [DATA / "stone.csv"])
        model, metrics = train(dataset, epochs=300, seed=7)
        self.assertGreater(metrics["validation_accuracy"], 0.85)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "model.npz"
            model.save(path)
            loaded = HandStateModel.load(path)
            np.testing.assert_allclose(
                loaded.predict_features(dataset.validation_x[:4]),
                model.predict_features(dataset.validation_x[:4]),
            )


if __name__ == "__main__":
    unittest.main()
