from __future__ import annotations

import importlib.util
import importlib
from pathlib import Path
import tempfile
import unittest

import numpy as np

from demo_model.models import (
    ARCHITECTURES,
    NumpyModel,
    create_torch_model,
    export_torch_model,
)
from demo_model.preprocessing import FILTER_SOS, WINDOW_SAMPLES
from demo_model.training import train_architecture


HAS_TORCH = importlib.util.find_spec("torch") is not None


class ModelArtifactTests(unittest.TestCase):
    def test_each_architecture_has_its_own_model_module(self):
        for architecture in ARCHITECTURES:
            with self.subTest(architecture=architecture):
                module = importlib.import_module(f"demo_model.architectures.{architecture}")
                self.assertTrue(callable(module.create_torch_model))
                self.assertTrue(callable(module.predict_logits))

    def test_logistic_numpy_model_applies_normalization_and_softmax(self):
        model = NumpyModel(
            architecture="logistic",
            input_mean=np.asarray([1.0, 2.0]),
            input_scale=np.asarray([2.0, 4.0]),
            parameters={
                "linear.weight": np.asarray([[1.0, 0.0], [0.0, 1.0]]),
                "linear.bias": np.asarray([0.0, 0.0]),
            },
        )

        probabilities = model.predict_proba(np.asarray([[3.0, 2.0]]))

        np.testing.assert_allclose(
            probabilities,
            [[0.7310585786300049, 0.2689414213699951]],
        )

    @unittest.skipUnless(HAS_TORCH, "PyTorch training extra is not installed")
    def test_all_exported_numpy_models_match_pytorch(self):
        import torch

        rng = np.random.default_rng(7)
        for architecture in ARCHITECTURES:
            for window_samples in (125, 250):
                with self.subTest(
                    architecture=architecture,
                    window_samples=window_samples,
                ):
                    torch.manual_seed(7)
                    source = create_torch_model(architecture)
                    if architecture == "cnn":
                        inputs = rng.normal(size=(3, 4, window_samples)).astype(np.float32)
                        mean = rng.normal(size=(4, 1)).astype(np.float64)
                        scale = rng.uniform(0.5, 2.0, size=(4, 1)).astype(np.float64)
                    else:
                        inputs = rng.normal(size=(3, 48)).astype(np.float32)
                        mean = rng.normal(size=48).astype(np.float64)
                        scale = rng.uniform(0.5, 2.0, size=48).astype(np.float64)
                    normalized = (inputs - mean) / scale
                    with torch.no_grad():
                        expected = torch.softmax(
                            source(torch.as_tensor(normalized, dtype=torch.float32)),
                            dim=1,
                        ).numpy()
                    with tempfile.TemporaryDirectory() as directory:
                        path = Path(directory) / f"{architecture}.npz"
                        export_torch_model(
                            path,
                            architecture,
                            source,
                            mean,
                            scale,
                            0.61,
                            window_samples=window_samples,
                            provenance={"run_id": "test-run"},
                        )
                        loaded = NumpyModel.load(path)
                    actual = loaded.predict_proba(inputs)

                    np.testing.assert_allclose(actual, expected, rtol=1e-5, atol=1e-6)
                    self.assertEqual(loaded.decision_threshold, 0.61)
                    self.assertEqual(loaded.cooldown_ns, 1_000_000_000)
                    self.assertEqual(loaded.window_samples, window_samples)
                    self.assertEqual(loaded.provenance, {"run_id": "test-run"})
                    np.testing.assert_allclose(loaded.filter_sos, FILTER_SOS)

    @unittest.skipUnless(HAS_TORCH, "PyTorch training extra is not installed")
    def test_all_architectures_train_deterministically_with_class_weights(self):
        rng = np.random.default_rng(19)
        labels = np.asarray([0, 1] * 8, dtype=np.int64)
        features = rng.normal(size=(len(labels), 48))
        features[:, 0] += labels * 2.0
        windows = rng.normal(size=(len(labels), 4, WINDOW_SAMPLES))
        windows[:, 0, :] += labels[:, None] * 0.2

        for architecture in ARCHITECTURES:
            with self.subTest(architecture=architecture):
                first = train_architecture(
                    architecture,
                    windows,
                    features,
                    labels,
                    epochs=2,
                    seed=5,
                )
                second = train_architecture(
                    architecture,
                    windows,
                    features,
                    labels,
                    epochs=2,
                    seed=5,
                )

                self.assertEqual(first.losses, second.losses)
                for name, value in first.model.state_dict().items():
                    np.testing.assert_array_equal(
                        value.detach().numpy(),
                        second.model.state_dict()[name].detach().numpy(),
                    )
                self.assertTrue(np.all(first.input_scale > 0.0))


if __name__ == "__main__":
    unittest.main()
