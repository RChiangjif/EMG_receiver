# Sit-to-Stand Demo Model Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Train and evaluate lightweight CH1-CH4 models that predict a sit-to-stand onset in the next 100 ms from the preceding 0.5 or one second of EXG, preserving all six candidates.

**Architecture:** A shared timestamp-aligned dataset and causal preprocessing pipeline feeds a logistic model, feature MLP, and raw-window 1D CNN. Four-session outer cross-validation compares event performance without session leakage; exported NPZ files run through NumPy for offline streaming replay.

**Tech Stack:** Python 3.10+, NumPy, SciPy, PyTorch for training only, pytest.

**Spec:** This plan records the approved conversation spec; there is no separate design document.

## Global Constraints

- Do not alter unrelated application logic; existing EXG behavior follows `reference/exg_program2/`.
- All camera/EXG alignment uses integer `timestamp_ns`.
- Model input is CH1-CH4, explicitly 125 or 250 samples per channel at nominal 250 Hz, as recorded in each artifact.
- Predict only `RISING`; remove every stand-straight target and every 160/170-degree rule.
- Training and NumPy replay use identical causal preprocessing.
- This phase does not integrate a production website plugin or set a minimum quality gate.

## Review Focus

- An invalid short-pose transition must be excluded, never silently relabeled as background.
- Pose `UNKNOWN` frames must break continuous sitting/standing runs.
- Counter wrap `250 -> 1` is continuous; any other discontinuity invalidates the input window.
- Cross-validation must never place windows from one session in both train and test.
- Exported NumPy inference must match PyTorch for all three architectures.

---

### Task 1: Camera labels and contamination intervals

**Files:**
- Create: `demo_model/labels.py`
- Create: `tests/demo_model/test_labels.py`

**Interfaces:**
- Produces camera observations, valid rise timestamps, posture-change timestamps, and merged invalid-transition exclusion intervals in integer nanoseconds.

- [ ] Parse body-state `predictions.csv` world landmarks and preserve `UNKNOWN` frames.
- [ ] Compute the existing mean left/right knee angle and mean left/right shoulder-hip-knee angle.
- [ ] Accept only `SITTING -> STANDING` transitions with at least one continuous second on each side.
- [ ] Select the earliest minimum hip-angle frame in the preceding one-second interval as rise onset.
- [ ] Merge `[transition - 1 s, transition + 1 s]` intervals for every rejected transition.
- [ ] Test boundaries, unknown interruption, onset selection, and interval merging with RED/GREEN cycles.

### Task 2: Causal EXG preprocessing and dataset construction

**Files:**
- Create: `demo_model/preprocessing.py`
- Create: `demo_model/dataset.py`
- Create: `tests/demo_model/test_preprocessing.py`
- Create: `tests/demo_model/test_dataset.py`

**Interfaces:**
- Consumes Task 1 labels and intervals.
- Produces session-tagged raw windows `[N, 4, 125]` or `[N, 4, 250]`, binary labels, timestamps, and 48-dimensional handcrafted features.

- [ ] Subtract each channel's trailing five-second rolling median sample by sample.
- [ ] Apply stateful fourth-order Butterworth 5-70 Hz bandpass with SOS filtering.
- [ ] Build windows every five samples (20 ms), after five seconds of baseline and the artifact's 0.5- or one-second filtered history.
- [ ] Label `RISING` iff an onset is in `(t, t + 100 ms]`; otherwise label `BACKGROUND`.
- [ ] Exclude windows with nonconsecutive `1..250` counters, a posture change in the prior 0.7 seconds, or any input/target overlap with an invalid-transition interval.
- [ ] Treat the named walking session as manually verified background.
- [ ] Test causal behavior, batch/stream agreement, counter rules, all exclusion boundaries, and feature shapes.

### Task 3: Three trainable/exportable models

**Files:**
- Create: `demo_model/models.py`
- Create: `demo_model/training.py`
- Create: `tests/demo_model/test_models.py`
- Modify: `pyproject.toml`

**Interfaces:**
- Consumes Task 2 raw windows/features.
- Produces PyTorch logistic, 48-32-16-2 MLP, and two-layer 1D CNN models plus versioned NPZ NumPy inference artifacts.

- [ ] Add a `demo-training` optional dependency on `torch>=2.7,<2.15`.
- [ ] Implement the three fixed architectures and class-weighted deterministic training.
- [ ] Store preprocessing metadata, normalization, labels, weights, decision threshold, and one-second cooldown in NPZ.
- [ ] Implement pure NumPy inference and verify each architecture against PyTorch within numerical tolerance.

### Task 4: Session-level evaluation, CLI, and replay

**Files:**
- Create: `demo_model/train.py`
- Create: `demo_model/replay.py`
- Create: `tests/demo_model/test_evaluation.py`
- Create: `tests/demo_model/test_cli.py`

**Interfaces:**
- Provides registry-backed `python -m demo_model.train --sessions sessions --store demo_model/artifacts --window-seconds 0.5 --window-seconds 1.0` and `python -m demo_model.replay --model MODEL --session SESSION`.

- [ ] Run four outer folds so each session is held out exactly once.
- [ ] Select each fold's threshold using training sessions only; match triggered predictions one-to-one to future events and apply a one-second cooldown.
- [ ] Report event precision/recall/F1 on movement sessions and false triggers/minute on walking.
- [ ] Select the candidate architecture by out-of-fold event F1, then parameter count, NPZ size, and p95 inference latency.
- [ ] Emit labels, exclusions, fold predictions, metrics, and three final NPZ files per immutable window-length run without production plugin integration.
- [ ] Implement chronological NumPy replay and report p50/p95 inference time.

### Task 5: End-to-end verification and documentation

**Files:**
- Create: `demo_model/README.md`
- Modify: `.gitignore`

- [ ] Document data rules, commands, artifacts, and the deliberate stage gate before website integration.
- [ ] Ignore generated `demo_model/artifacts/` while retaining source and tests.
- [ ] Run focused tests, complete pytest, real-data dataset generation, training when PyTorch is available, and replay benchmark.
- [ ] Confirm reports list raw/accepted/rejected transitions and exclusions per session.
