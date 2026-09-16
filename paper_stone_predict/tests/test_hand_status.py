import tempfile
import unittest
from pathlib import Path

import numpy as np

from hand_model import LABELS, WINDOW_SAMPLES, HandStateModel, extract_features
from realtime_hand_status import StreamingClassifier, decode_packet
from train_model import build_dataset, train


PROJECT_DIRECTORY = Path(__file__).resolve().parents[1]


class HandStatusTest(unittest.TestCase):
    def test_packet_decoder_reads_ch1_and_acc_only(self):
        packet = bytearray(232)
        packet[1] = 0xDE
        packet[-4] = 0xEF
        packet[-3] = 0xBE
        expected_acc = np.asarray(
            [[-1000, 10, 300], [0, -20, 400], [1000, 30, -500]],
            dtype=np.int16,
        )
        for axis in range(3):
            packet[2 + axis * 6 : 8 + axis * 6] = expected_acc[:, axis].astype(
                "<i2"
            ).tobytes()
        expected_raw = np.asarray([-123456, -1, 0, 1, 123456] + list(range(8)))
        for sample, raw_value in enumerate(expected_raw):
            encoded = int(raw_value) % (16**6)
            position = 20 + sample * 4
            packet[position : position + 4] = bytes(
                (
                    encoded & 0xFF,
                    (encoded >> 8) & 0xFF,
                    (encoded >> 16) & 0xFF,
                    sample,
                )
            )

        # Both BLE's bytearray form and immutable bytes must decode identically.
        ch1, sample_ids, acceleration = decode_packet(bytes(packet))
        np.testing.assert_array_equal(sample_ids, np.arange(13))
        np.testing.assert_allclose(ch1, expected_raw * 4.5 / 24 / (2**23))
        np.testing.assert_array_equal(acceleration, expected_acc)

    def test_feature_shape_and_input_validation(self):
        time_s = np.arange(WINDOW_SAMPLES) / 250.0
        signal = 0.001 * np.sin(2 * np.pi * 30 * time_s)
        features = extract_features(signal)
        self.assertEqual(features.shape, (13,))
        self.assertTrue(np.all(np.isfinite(features)))
        with self.assertRaises(ValueError):
            extract_features(signal[:-1])

    def test_training_model_round_trip_and_streaming(self):
        dataset = build_dataset(
            [PROJECT_DIRECTORY / "data" / "paper.csv"],
            [PROJECT_DIRECTORY / "data" / "stone.csv"],
        )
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

        classifier = StreamingClassifier(model)
        paper_signal = np.genfromtxt(
            PROJECT_DIRECTORY / "data" / "paper.csv",
            delimiter=",",
            names=True,
        )["CH1"]
        predictions = classifier.push(paper_signal[: WINDOW_SAMPLES + 50])
        self.assertEqual(len(predictions), 2)
        self.assertIn(predictions[-1].state, LABELS)


if __name__ == "__main__":
    unittest.main()
