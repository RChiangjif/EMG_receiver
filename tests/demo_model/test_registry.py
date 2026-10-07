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
from demo_model.registry import (
    promote_model,
    rebuild_index,
    update_latest_alias,
)


class RegistryTests(unittest.TestCase):
    def _dataset(self, root: Path):
        session = root / "session-a" / "exg"
        session.mkdir(parents=True)
        (session / "samples.csv").write_text(
            "timestamp_ns,counter,CH1,CH2,CH3,CH4\n1,1,0,0,0,0\n",
            encoding="utf-8",
        )
        return fingerprint_sessions((session.parent,))

    def _completed_run(self, store: Path, dataset, window_samples: int):
        writer = begin_run(
            store,
            ExperimentConfig(window_samples=window_samples, epochs=20, seed=0),
            dataset,
        )
        for architecture in ("logistic", "mlp", "cnn"):
            writer.paths.model(architecture).write_bytes(architecture.encode("ascii"))
        writer.paths.metrics.write_text("{}\n", encoding="utf-8")
        writer.paths.labels.write_text("labels\n", encoding="utf-8")
        writer.paths.exclusions.write_text("exclusions\n", encoding="utf-8")
        writer.paths.oof_predictions.write_text("oof\n", encoding="utf-8")
        return writer.finalize("cnn")

    def test_rebuild_index_is_deterministic_and_excludes_invalid_runs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "artifacts"
            dataset = self._dataset(root)
            run_1000 = self._completed_run(store, dataset, 250)
            run_500 = self._completed_run(store, dataset, 125)
            corrupt = self._completed_run(store, dataset, 125)
            (corrupt.path / "models" / "cnn" / "model.npz").write_bytes(b"corrupt")
            incomplete = store / "runs" / "incomplete"
            incomplete.mkdir()
            (incomplete / "manifest.json").write_text(
                '{"status":"staging"}\n',
                encoding="utf-8",
            )
            malformed = self._completed_run(store, dataset, 250)
            malformed_manifest_path = malformed.path / "manifest.json"
            malformed_manifest = json.loads(
                malformed_manifest_path.read_text(encoding="utf-8")
            )
            malformed_manifest.pop("config")
            malformed_manifest_path.write_text(
                json.dumps(malformed_manifest),
                encoding="utf-8",
            )

            first = rebuild_index(store)
            second = rebuild_index(store)

            expected_ids = sorted((run_500.run_id, run_1000.run_id))
            self.assertEqual([item["run_id"] for item in first["runs"]], expected_ids)
            self.assertEqual(second, first)
            self.assertEqual(
                json.loads((store / "index.json").read_text(encoding="utf-8")),
                first,
            )

    def test_latest_aliases_are_per_window_and_promotion_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = root / "artifacts"
            dataset = self._dataset(root)
            run_500 = self._completed_run(store, dataset, 125)
            run_1000 = self._completed_run(store, dataset, 250)

            alias_500 = update_latest_alias(store, run_500)
            alias_1000 = update_latest_alias(store, run_1000)

            self.assertEqual(alias_500.name, "latest-w0500ms.json")
            self.assertEqual(alias_1000.name, "latest-w1000ms.json")
            self.assertEqual(
                json.loads(alias_500.read_text())["run_id"],
                run_500.run_id,
            )
            self.assertEqual(
                json.loads(alias_1000.read_text())["run_id"],
                run_1000.run_id,
            )
            self.assertFalse((store / "aliases" / "promoted.json").exists())

            promoted_path = promote_model(store, run_500.run_id, "logistic")
            promoted = json.loads(promoted_path.read_text(encoding="utf-8"))

            self.assertEqual(promoted["run_id"], run_500.run_id)
            self.assertEqual(promoted["architecture"], "logistic")
            self.assertEqual(
                promoted["model_path"],
                f"runs/{run_500.run_id}/models/logistic/model.npz",
            )
            self.assertRegex(promoted["sha256"], r"^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
