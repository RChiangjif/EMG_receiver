from __future__ import annotations

from pathlib import Path
import unittest

from demo_model.replay import build_parser as replay_parser
from demo_model.replay import replay_session
from demo_model.train import build_parser as train_parser
from demo_model.models import create_torch_model, export_torch_model
from demo_model.dataset import FEATURE_NAMES
from demo_model.preprocessing import BASELINE_SAMPLES, WINDOW_SAMPLES
import csv
import numpy as np
import tempfile


class DemoCliTests(unittest.TestCase):
    def test_training_defaults_to_project_sessions_and_artifact_store(self):
        args = train_parser().parse_args([])

        self.assertEqual(args.sessions, Path("sessions"))
        self.assertEqual(args.store, Path("demo_model/artifacts"))
        self.assertEqual(args.window_seconds, (1.0,))
        self.assertEqual(args.seed, 7)
        self.assertGreater(args.epochs, 0)

    def test_training_accepts_both_window_lengths_in_one_run(self):
        args = train_parser().parse_args([
            "--window-seconds",
            "0.5",
            "--window-seconds",
            "1.0",
        ])

        self.assertEqual(args.window_seconds, (0.5, 1.0))

    def test_replay_requires_model_and_session(self):
        args = replay_parser().parse_args([
            "--model",
            "candidate.npz",
            "--session",
            "sessions/example",
        ])

        self.assertEqual(args.model, Path("candidate.npz"))
        self.assertEqual(args.session, Path("sessions/example"))

    def test_replay_runs_exported_numpy_model_on_chronological_session(self):
        sample_count = BASELINE_SAMPLES + 250 + 15
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = root / "capture(walking)"
            (session / "exg").mkdir(parents=True)
            with (session / "exg" / "samples.csv").open("w", newline="", encoding="utf-8") as output:
                writer = csv.writer(output)
                writer.writerow(["timestamp_ns", "sensor_tick", "counter", "CH1", "CH2", "CH3", "CH4"])
                for index in range(sample_count):
                    writer.writerow([index * 4_000_000, index, index % 250 + 1, 0.001, 0.002, 0.003, 0.004])
            for window_samples, expected_count in ((125, 29), (250, 4)):
                with self.subTest(window_samples=window_samples):
                    model_path = root / f"model-{window_samples}.npz"
                    model = create_torch_model("logistic")
                    export_torch_model(
                        model_path,
                        "logistic",
                        model,
                        np.zeros(len(FEATURE_NAMES)),
                        np.ones(len(FEATURE_NAMES)),
                        0.5,
                        window_samples=window_samples,
                        provenance={"run_id": f"window-{window_samples}"},
                    )

                    report = replay_session(model_path, session)

                    self.assertEqual(report["session_id"], "capture(walking)")
                    self.assertEqual(report["window_samples"], window_samples)
                    self.assertEqual(report["prediction_count"], expected_count)
                    self.assertGreaterEqual(report["p95_ms"], 0.0)


if __name__ == "__main__":
    unittest.main()
