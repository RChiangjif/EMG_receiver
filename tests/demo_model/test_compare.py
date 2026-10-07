from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from demo_model.artifacts_store import (
    ExperimentConfig,
    begin_run,
    fingerprint_sessions,
)
from demo_model.compare import compare_runs


class CompareRunsTests(unittest.TestCase):
    def _dataset(self, root: Path):
        session = root / "session-a" / "exg"
        session.mkdir(parents=True)
        (session / "samples.csv").write_text(
            "timestamp_ns,counter,CH1,CH2,CH3,CH4\n1,1,0,0,0,0\n",
            encoding="utf-8",
        )
        return fingerprint_sessions((session.parent,))

    def _run(self, store: Path, dataset, window_samples: int):
        writer = begin_run(
            store,
            ExperimentConfig(window_samples=window_samples, epochs=20, seed=7),
            dataset,
        )
        metrics = {}
        for index, architecture in enumerate(("logistic", "mlp", "cnn")):
            writer.paths.model(architecture).write_bytes(
                f"{window_samples}-{architecture}".encode("ascii")
            )
            metrics[architecture] = {
                "event_precision": 0.1 + index / 10,
                "event_recall": 0.2 + index / 10,
                "event_f1": 0.3 + index / 10,
                "walking_false_triggers_per_minute": float(index),
                "threshold": 0.8,
                "parameter_count": 100 + index,
                "npz_bytes": writer.paths.model(architecture).stat().st_size,
                "p50_ms": 0.01,
                "p95_ms": 0.02,
            }
        writer.paths.metrics.write_text(
            json.dumps({"architectures": metrics}),
            encoding="utf-8",
        )
        writer.paths.labels.write_text("labels\n", encoding="utf-8")
        writer.paths.exclusions.write_text("exclusions\n", encoding="utf-8")
        writer.paths.oof_predictions.write_text("oof\n", encoding="utf-8")
        return writer.finalize("cnn")

    def test_comparison_contains_six_verified_stably_ordered_models(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "artifacts"
            dataset = self._dataset(root)
            run_1000 = self._run(store, dataset, 250)
            run_500 = self._run(store, dataset, 125)

            report = compare_runs(store, (run_1000.run_id, run_500.run_id))

            self.assertEqual(len(report["rows"]), 6)
            self.assertEqual(
                [
                    (row["window_samples"], row["architecture"])
                    for row in report["rows"]
                ],
                [
                    (125, "logistic"),
                    (125, "mlp"),
                    (125, "cnn"),
                    (250, "logistic"),
                    (250, "mlp"),
                    (250, "cnn"),
                ],
            )
            for row in report["rows"]:
                self.assertTrue((store / row["model_path"]).is_file())
                self.assertRegex(row["sha256"], r"^[0-9a-f]{64}$")
            comparison_path = store / "comparisons" / f'{report["comparison_id"]}.json'
            self.assertEqual(json.loads(comparison_path.read_text()), report)

    def test_comparison_rejects_different_training_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "artifacts"
            first_dataset = self._dataset(root / "first")
            second_dataset = self._dataset(root / "second")
            second_file = root / "second" / "session-a" / "exg" / "samples.csv"
            second_file.write_text(second_file.read_text() + "2,2,1,1,1,1\n")
            second_dataset = fingerprint_sessions((second_file.parent.parent,))
            first = self._run(store, first_dataset, 125)
            second = self._run(store, second_dataset, 250)

            with self.assertRaisesRegex(ValueError, "dataset fingerprints differ"):
                compare_runs(store, (first.run_id, second.run_id))


if __name__ == "__main__":
    unittest.main()
