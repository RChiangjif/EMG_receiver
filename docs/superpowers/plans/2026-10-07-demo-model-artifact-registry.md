# Demo Model Artifact Registry Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Preserve and reproduce all six sit-to-stand candidates—0.5 s and 1.0 s inputs for logistic, MLP, and CNN—without later training runs overwriting earlier models or their evidence.

**Architecture:** Parameterize the existing dataset/export/replay path by `window_samples`, then store each completed experiment in an immutable run directory. A rebuildable JSON registry and JSON aliases identify the latest run for each window length; an explicit promotion pointer identifies a deployment candidate, so training never silently changes the deployed model.

**Tech Stack:** Python 3.10+, NumPy NPZ/JSON/CSV, SciPy, PyTorch for training only, `hashlib.sha256`, `unittest`.

**Spec:** This plan records the approved conversation spec; there is no separate design document.

## Global Constraints

- Preserve the existing camera-label, invalid-transition, packet-loss, posture-history, preprocessing, prediction-horizon, fold, threshold, and architecture logic.
- Support exactly the approved 125-sample (0.5 s) and 250-sample (1.0 s) CH1-CH4 inputs at 250 Hz in the first registry version.
- Keep all six model files; never use `best_model.npz` as the only surviving copy of a run.
- Training may update `latest-w0500ms.json` or `latest-w1000ms.json`, but must never update `promoted.json`; promotion is a separate explicit command.
- Store generated runs under `demo_model/artifacts/`; the completed artifact store is versioned along with source, tests, plans, and documentation for cross-device Review.
- Preserve loading of existing format-version-1 NPZ files while adding provenance metadata to new artifacts.
- Continue working directly in the current checkout as previously authorized; do not change unrelated application logic.

## Artifact Layout

```text
demo_model/artifacts/
├── index.json
├── aliases/
│   ├── latest-w0500ms.json
│   ├── latest-w1000ms.json
│   └── promoted.json                 # exists only after explicit promotion
├── comparisons/
│   └── <comparison-id>.json
└── runs/
    └── <run-id>/
        ├── manifest.json
        ├── metrics.json
        ├── labels.csv
        ├── exclusions.csv
        ├── oof_predictions.csv
        ├── checksums.json
        └── models/
            ├── logistic.npz
            ├── mlp.npz
            └── cnn.npz
```

`run-id` is `<YYYYMMDDTHHMMSSffffffZ>-w<window_ms:04d>ms-e<epochs:04d>-s<seed>-<data_sha8>`. The UTC microsecond timestamp prevents overwrites; the config and data suffix make a directory understandable without opening it. `manifest.json` is authoritative and contains schema version, completion status, exact configuration, included session IDs, per-file data SHA-256 values, aggregate data fingerprint, source fingerprint, git commit/dirty state, Python/NumPy/SciPy/PyTorch versions, selected architecture, and relative model/report paths.

## Review Focus

- Replaying a 125-sample model while the application default is 250 samples must use the model's embedded `window_samples`, not the module default.
- A failed or interrupted run must not appear as complete in `index.json` or replace a latest alias.
- Repeating a run with the same data/config must create another immutable run rather than overwrite the first.
- Registry rebuild must ignore incomplete directories and reject checksum-mismatched completed runs.
- Promotion must resolve to an existing run/model whose SHA-256 matches the manifest; training alone must not change it.

---

### Task 1: Make window length an explicit model/dataset interface

**Files:**
- Modify: `demo_model/preprocessing.py`
- Modify: `demo_model/dataset.py`
- Modify: `demo_model/models.py`
- Modify: `demo_model/replay.py`
- Modify: `tests/demo_model/test_dataset.py`
- Modify: `tests/demo_model/test_models.py`
- Modify: `tests/demo_model/test_cli.py`

**Interfaces:**
- Produces: `window_samples_for_seconds(window_seconds: float) -> int` accepting `0.5` and `1.0` as 125 and 250 samples.
- Produces: `build_session_dataset(session_path, *, window_samples: int) -> SessionDatasetResult`.
- Produces: `build_windows(..., *, session_id: str, window_samples: int) -> WindowDataset` and `extract_features(window, *, window_samples: int) -> np.ndarray`.
- Produces: `export_torch_model(..., *, window_samples: int, provenance: dict[str, str]) -> None`.
- Consumes: `NumpyModel.window_samples` in `replay_session()` before dataset construction.

- [ ] **Step 1: Write failing dual-window dataset tests**

Add `test_build_windows_supports_125_and_250_samples` and assert `[N, 4, 125]` and `[N, 4, 250]` shapes, 48 features in both cases, identical 100 ms target semantics, and unchanged exclusion behavior.

- [ ] **Step 2: Run the dataset tests and verify the explicit argument is unsupported**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_dataset -v`

Expected: FAIL because `build_windows()` and `extract_features()` do not accept `window_samples`.

- [ ] **Step 3: Parameterize dataset windowing and feature extraction**

Use the passed sample count for endpoints, reshaping, Hann windows, and FFT frequencies. Retain 250 samples as the default only for backward-compatible callers; training and replay must always pass an explicit value.

- [ ] **Step 4: Write failing artifact/replay tests for both window sizes**

For each architecture and both 125/250 samples, export/load a model, assert `window_samples` round-trips, assert NumPy matches PyTorch, and assert replay prediction count is derived from the artifact's window size even when the current default differs.

- [ ] **Step 5: Run the artifact/replay tests and verify the 125-sample replay fails**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_models tests.demo_model.test_cli -v`

Expected: FAIL because export and replay currently use the module-level 250-sample constant.

- [ ] **Step 6: Make export and replay artifact-driven**

Bump new exports to format version 2, embed `window_samples` plus provenance strings, accept both format versions in `NumpyModel.load()`, and pass `model.window_samples` through replay dataset/feature construction.

- [ ] **Step 7: Run focused tests**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_dataset tests.demo_model.test_models tests.demo_model.test_cli -v`

Expected: PASS.

- [ ] **Step 8: Commit Task 1**

```bash
git add demo_model/preprocessing.py demo_model/dataset.py demo_model/models.py demo_model/replay.py tests/demo_model/test_dataset.py tests/demo_model/test_models.py tests/demo_model/test_cli.py
git commit -m "feat: support versioned demo model window sizes"
```

### Task 2: Add immutable run storage and provenance manifests

**Files:**
- Create: `demo_model/artifacts_store.py`
- Create: `tests/demo_model/test_artifacts_store.py`

**Interfaces:**
- Produces: frozen `ExperimentConfig(window_samples: int, epochs: int, seed: int)` with `window_ms` and JSON serialization.
- Produces: `fingerprint_sessions(session_paths: Sequence[Path]) -> DatasetFingerprint` with sorted relative file paths, individual SHA-256 values, and an aggregate SHA-256.
- Produces: `begin_run(store_root: Path, config: ExperimentConfig, dataset: DatasetFingerprint) -> RunWriter`.
- Produces: `RunWriter.paths`, `RunWriter.finalize(selected_architecture: str) -> RunRecord`, and `RunWriter.abort() -> None`.
- Produces: `verify_run(run_path: Path) -> RunRecord`, validating `manifest.json` and every path/hash in `checksums.json`.

- [ ] **Step 1: Write failing manifest and immutability tests**

Cover the exact run-ID pattern, all required manifest fields, separate `models/` paths, SHA-256 verification, and two identical configurations producing distinct run directories.

- [ ] **Step 2: Run the storage tests and verify the module is missing**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_artifacts_store -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement configuration, fingerprints, and staging**

Write into `runs/.staging/<run-id>/`; calculate data hashes by streaming file contents and source fingerprint from sorted `demo_model/*.py` contents. Record the current git commit and dirty flag without requiring a clean tree.

- [ ] **Step 4: Implement atomic completion**

`finalize()` writes checksums and a `status: complete` manifest, atomically renames staging to `runs/<run-id>`, and only then returns the immutable `RunRecord`. `abort()` leaves no completed record or alias.

- [ ] **Step 5: Add interrupted-run and corruption tests**

Assert staging runs are absent from registry candidates, an interrupted run cannot replace an alias, and modifying a model after finalization makes `verify_run()` fail.

- [ ] **Step 6: Run storage tests**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_artifacts_store -v`

Expected: PASS.

- [ ] **Step 7: Commit Task 2**

```bash
git add demo_model/artifacts_store.py tests/demo_model/test_artifacts_store.py
git commit -m "feat: add immutable demo model run storage"
```

### Task 3: Train into the registry and maintain rebuildable aliases

**Files:**
- Modify: `demo_model/train.py`
- Create: `demo_model/registry.py`
- Create: `tests/demo_model/test_registry.py`
- Modify: `tests/demo_model/test_cli.py`

**Interfaces:**
- Produces: `run_training(..., *, window_samples: int, epochs: int, seed: int, run_writer: RunWriter) -> dict`.
- Produces: `rebuild_index(store_root: Path) -> dict`, scanning only verified completed manifests and atomically replacing `index.json`.
- Produces: `update_latest_alias(store_root: Path, record: RunRecord) -> Path`, updating only the matching window alias after verification.
- Produces: `promote_model(store_root: Path, run_id: str, architecture: str) -> Path`, explicitly writing `aliases/promoted.json` after verification.
- CLI: `python -m demo_model.train --window-seconds 0.5 --window-seconds 1.0 --epochs 20 --seed 7 --store demo_model/artifacts`.
- CLI: `python -m demo_model.registry list|rebuild|promote`.

- [ ] **Step 1: Write failing registry tests**

Assert index rebuild order is deterministic, incomplete/corrupt runs are excluded, latest aliases are independent for 500/1000 ms, training does not create/change `promoted.json`, and promotion stores run ID, architecture, relative NPZ path, and SHA-256.

- [ ] **Step 2: Run registry tests and verify the API is missing**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_registry -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement index, latest aliases, and explicit promotion**

Write JSON through a sibling temporary file followed by `Path.replace()`. Store relative paths only so the model store can be moved with the project.

- [ ] **Step 4: Write failing training-CLI tests**

Assert repeated `--window-seconds` parsing yields `(0.5, 1.0)`, each experiment receives its explicit sample count, output paths are inside its run directory, all three unique NPZ files remain present, and aliases change only after successful finalization.

- [ ] **Step 5: Route training outputs through `RunWriter`**

Move the existing report/audit/model writes without changing their contents or selection logic. Add `window_seconds`, `window_samples`, `seed`, `run_id`, and data/source fingerprints to `metrics.json` and NPZ provenance.

- [ ] **Step 6: Run CLI and registry tests**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_cli tests.demo_model.test_registry -v`

Expected: PASS.

- [ ] **Step 7: Commit Task 3**

```bash
git add demo_model/train.py demo_model/registry.py tests/demo_model/test_cli.py tests/demo_model/test_registry.py
git commit -m "feat: register persistent demo model experiments"
```

### Task 4: Generate and preserve the six-model comparison

**Files:**
- Create: `demo_model/compare.py`
- Create: `tests/demo_model/test_compare.py`
- Generate: `demo_model/artifacts/runs/<0.5-s-run-id>/...`
- Generate: `demo_model/artifacts/runs/<1.0-s-run-id>/...`
- Generate: `demo_model/artifacts/comparisons/<comparison-id>.json`

**Interfaces:**
- Produces: `compare_runs(store_root: Path, run_ids: Sequence[str]) -> dict`.
- Comparison rows contain run ID, window samples/seconds, architecture, event precision/recall/F1, walking false triggers/minute, threshold, parameter count, NPZ bytes, p50/p95 latency, model path, and SHA-256.

- [ ] **Step 1: Write failing comparison tests**

Given verified 500 ms and 1000 ms fixture runs, assert exactly six rows, stable ordering by window then architecture, and every row resolves to a checksum-verified NPZ.

- [ ] **Step 2: Run comparison tests and verify the module is missing**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_compare -v`

Expected: FAIL with `ModuleNotFoundError`.

- [ ] **Step 3: Implement comparison generation**

Reject mixed data fingerprints in one comparison by default so window length is the controlled variable. Record both run manifests and write the comparison JSON atomically.

- [ ] **Step 4: Run comparison tests**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest tests.demo_model.test_compare -v`

Expected: PASS.

- [ ] **Step 5: Train both windows in one invocation**

Run:

```bash
env PYTHONPATH=src:. .venv/bin/python -m demo_model.train \
  --sessions sessions \
  --store demo_model/artifacts \
  --window-seconds 0.5 \
  --window-seconds 1.0 \
  --epochs 20 \
  --seed 7
```

Expected: two completed verified runs, six unique model NPZ files, independent latest aliases, and no automatic `promoted.json` change.

- [ ] **Step 6: Generate and audit the comparison**

Run: `env PYTHONPATH=src:. .venv/bin/python -m demo_model.compare --store demo_model/artifacts --latest-windows 0.5 1.0`

Expected: six rows; both runs have identical session/data fingerprints; every checksum passes; 76 accepted and 10 rejected events remain unchanged.

- [ ] **Step 7: Replay all six models**

Run each model against `sessions/20261007_040658_1`; assert 0.5 s models report 125 samples, 1.0 s models report 250 samples, and every replay completes with finite p50/p95 latency.

- [ ] **Step 8: Commit Task 4 source and tests**

Generated artifacts remain ignored.

```bash
git add demo_model/compare.py tests/demo_model/test_compare.py
git commit -m "feat: compare preserved demo model runs"
```

### Task 5: Document operations and verify the complete store

**Files:**
- Modify: `demo_model/README.md`
- Modify: `docs/superpowers/plans/2026-10-07-sit-to-stand-demo-model.md`

**Interfaces:**
- Documents training, listing, comparison, replay by exact model path, explicit promotion, registry rebuild, backup boundaries, and recovery from an incomplete run.

- [ ] **Step 1: Document the lifecycle**

Explain that `runs/` is immutable evidence, `latest-*` is convenience, `promoted.json` changes only by explicit command, and keeping the entire versioned `demo_model/artifacts/` directory preserves models plus provenance.

- [ ] **Step 2: Document the six-model matrix**

Include the exact paths and comparison command for 0.5/1.0 s × logistic/MLP/CNN. State that model selection remains a human decision because event F1 and walking false-trigger rate currently trade off.

- [ ] **Step 3: Run focused and complete tests**

Run: `env PYTHONPATH=src:. .venv/bin/python -m unittest discover -s tests/demo_model -v`

Expected: all demo-model tests PASS.

Run: `make test`

Expected: complete suite PASS.

- [ ] **Step 4: Verify registry and artifacts**

Run: `env PYTHONPATH=src:. .venv/bin/python -m demo_model.registry rebuild --store demo_model/artifacts`

Expected: two verified runs, six unique models, two latest aliases, matching data fingerprints, and no promoted alias unless the user explicitly chose one.

- [ ] **Step 5: Commit documentation**

```bash
git add demo_model/README.md docs/superpowers/plans/2026-10-07-sit-to-stand-demo-model.md docs/superpowers/plans/2026-10-07-demo-model-artifact-registry.md
git commit -m "docs: describe demo model artifact lifecycle"
```

## Acceptance Checklist

- [ ] Both 0.5 s and 1.0 s experiments are reproducible from explicit CLI configuration.
- [ ] Six unique NPZ model files coexist and pass checksum verification.
- [ ] Each model can replay independently using its embedded window size.
- [ ] Metrics, labels, exclusions, OOF predictions, data hashes, source hashes, and environment versions remain attached to each run.
- [ ] New training runs never overwrite completed runs or silently change the promoted model.
- [ ] `index.json` is rebuildable from verified manifests.
- [ ] Focused tests and `make test` pass.
