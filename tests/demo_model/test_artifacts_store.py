from __future__ import annotations

import json
from pathlib import Path
import tempfile
import unittest

from demo_model.artifacts_store import (
    ExperimentConfig,
    begin_run,
    fingerprint_sessions,
    verify_run,
)


class ArtifactStoreTests(unittest.TestCase):
    def _session(self, root: Path, name: str = "session-a") -> Path:
        session = root / name
        (session / "exg").mkdir(parents=True)
        (session / "exg" / "samples.csv").write_text(
            "timestamp_ns,counter,CH1,CH2,CH3,CH4\n1,1,0,0,0,0\n",
            encoding="utf-8",
        )
        if "walking" not in name:
            pose = session / "plugins" / "mediapipe_body_state"
            pose.mkdir(parents=True)
            (pose / "predictions.csv").write_text(
                "timestamp_ns,pose_detected\n1,true\n",
                encoding="utf-8",
            )
        return session

    def _complete_files(self, writer) -> None:
        for architecture in ("logistic", "mlp", "cnn"):
            writer.paths.model(architecture).write_bytes(
                f"model-{architecture}".encode("ascii")
            )
        writer.paths.metrics.write_text("{}\n", encoding="utf-8")
        writer.paths.labels.write_text("label\n", encoding="utf-8")
        writer.paths.exclusions.write_text("exclusion\n", encoding="utf-8")
        writer.paths.oof_predictions.write_text("prediction\n", encoding="utf-8")

    def test_completed_runs_are_unique_versioned_and_checksum_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            session = self._session(root)
            dataset = fingerprint_sessions((session,))
            config = ExperimentConfig(window_samples=125, epochs=20, seed=0)

            first = begin_run(root / "artifacts", config, dataset)
            second = begin_run(root / "artifacts", config, dataset)

            self.assertNotEqual(first.run_id, second.run_id)
            self.assertRegex(
                first.run_id,
                r"^\d{8}T\d{12}Z-w0500ms-e0020-s0-[0-9a-f]{8}$",
            )
            self.assertEqual(first.paths.root.parent.name, ".staging")
            self.assertEqual(first.paths.models.name, "models")
            self._complete_files(first)
            record = first.finalize("cnn")

            self.assertEqual(record.path.parent.name, "runs")
            self.assertFalse(first.paths.root.exists())
            verified = verify_run(record.path)
            self.assertEqual(verified.run_id, first.run_id)
            manifest = json.loads((record.path / "manifest.json").read_text())
            self.assertEqual(manifest["schema_version"], 1)
            self.assertEqual(manifest["status"], "complete")
            self.assertEqual(manifest["config"]["window_samples"], 125)
            self.assertEqual(manifest["config"]["window_ms"], 500)
            self.assertEqual(manifest["selected_architecture"], "cnn")
            self.assertEqual(manifest["session_ids"], ["session-a"])
            self.assertEqual(manifest["dataset_sha256"], dataset.sha256)
            self.assertIn("source_sha256", manifest)
            self.assertEqual(manifest["source_sha256"], first.source_sha256)
            self.assertIn("git", manifest)
            self.assertIn("environment", manifest)
            self.assertEqual(
                manifest["models"]["cnn"],
                "models/cnn/model.npz",
            )
            self.assertEqual(record.path / manifest["models"]["cnn"], record.path / "models" / "cnn" / "model.npz")
            self.assertEqual(manifest["parameters"]["cnn"], "models/cnn/parameters.json")
            parameters = json.loads((record.path / manifest["parameters"]["cnn"]).read_text())
            self.assertEqual(parameters["architecture"], "cnn")
            self.assertEqual(parameters["experiment"]["window_samples"], 125)
            self.assertEqual(parameters["experiment"]["epochs"], 20)
            self.assertTrue((record.path / "checksums.json").is_file())

            second.abort()

    def test_abort_never_creates_a_completed_run(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = fingerprint_sessions((self._session(root),))
            writer = begin_run(
                root / "artifacts",
                ExperimentConfig(window_samples=250, epochs=20, seed=0),
                dataset,
            )
            staging = writer.paths.root

            writer.abort()

            self.assertFalse(staging.exists())
            completed = [
                path
                for path in (root / "artifacts" / "runs").iterdir()
                if path.name != ".staging"
            ]
            self.assertEqual(completed, [])

    def test_verify_run_rejects_a_modified_model(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = fingerprint_sessions((self._session(root),))
            writer = begin_run(
                root / "artifacts",
                ExperimentConfig(window_samples=250, epochs=20, seed=0),
                dataset,
            )
            self._complete_files(writer)
            record = writer.finalize("cnn")
            (record.path / "models" / "cnn" / "model.npz").write_bytes(b"changed")

            with self.assertRaisesRegex(ValueError, "checksum mismatch"):
                verify_run(record.path)

    def test_verify_run_requires_checksums_for_every_model_and_report(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = fingerprint_sessions((self._session(root),))
            writer = begin_run(
                root / "artifacts",
                ExperimentConfig(window_samples=125, epochs=20, seed=7),
                dataset,
            )
            self._complete_files(writer)
            record = writer.finalize("cnn")
            checksum_path = record.path / "checksums.json"
            checksums = json.loads(checksum_path.read_text(encoding="utf-8"))
            checksums.pop("models/cnn/model.npz")
            checksum_path.write_text(json.dumps(checksums), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "checksum inventory"):
                verify_run(record.path)

    def test_verify_run_rejects_complete_manifest_without_required_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            dataset = fingerprint_sessions((self._session(root),))
            writer = begin_run(
                root / "artifacts",
                ExperimentConfig(window_samples=250, epochs=20, seed=7),
                dataset,
            )
            self._complete_files(writer)
            record = writer.finalize("cnn")
            manifest_path = record.path / "manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest.pop("config")
            manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

            with self.assertRaisesRegex(ValueError, "invalid manifest"):
                verify_run(record.path)


if __name__ == "__main__":
    unittest.main()
