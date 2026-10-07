# Sit-to-Stand Demo Model

This folder contains training, immutable artifact storage, offline replay, and
the NumPy runtime used by the dashboard for predicting a sit-to-stand onset
from CH1-CH4. The registry candidates appear as non-recording model modules;
they do not modify the session schema or write plugin CSV files.

## Data and labels

- EXG and camera data are aligned only by integer `timestamp_ns`.
- The artifact selects either the latest 125 samples (0.5 seconds) or 250
  samples (one second) at 250 Hz from CH1-CH4.
- A target is positive when the camera-derived rise onset is in the next
  100 ms. Predictions are evaluated every five samples (20 ms).
- Camera state uses the existing mean left/right knee angle rule: below 135
  degrees is `SITTING`, otherwise `STANDING`. A missing pose is `UNKNOWN` and
  breaks a continuous pose run.
- A `SITTING -> STANDING` transition is usable only when both the preceding
  continuous sitting run and following continuous standing run last at least
  one second.
- Rise onset is the earliest frame with the minimum mean left/right
  shoulder-hip-knee angle in the one second before a usable transition.
- Every rejected transition creates a contamination interval from one second
  before through one second after the transition. Any input window or future
  100 ms target interval touching it is excluded, never relabeled as
  background.
- A window is also excluded when its counters are not consecutive under the
  device's `1..250` cycle, or when a pose change occurred in the preceding
  0.7 seconds.
- `20261007_041641_1(walking)` is manually verified walking/background data and
  is included even though its pose detections are sparse.

## Causal preprocessing

Each channel sample is centered by the median of that channel's preceding
five seconds. A stateful fourth-order 5-70 Hz Butterworth SOS bandpass is then
applied. Training and NumPy replay use the same implementation. The first
prediction is available after five seconds of baseline plus the artifact's
0.5- or one-second model window.

## Models and evaluation

The comparison trains three deterministic, class-weighted models:

- logistic regression on 48 time/frequency features;
- a 48-32-16-2 feature MLP;
- a two-layer 1D CNN on the filtered `[4, 125]` or `[4, 250]` waveform.

Four outer folds hold out each session exactly once. Each held-out fold is
scored using a threshold selected from its training sessions only; those
independent counts are summed for model comparison. A separate deployment
threshold is calibrated from the complete out-of-fold predictions and stored
in the exported model. Events are matched one-to-one within the 100 ms forecast
horizon, with a one-second trigger cooldown. The movement sessions report
event precision/recall/F1; the walking fold reports false triggers per minute.

PyTorch is required only to train. Exported NPZ models use pure NumPy for
replay. For a CPU-only environment:

```bash
.venv/bin/pip install 'torch>=2.7,<2.15' \
  --index-url https://download.pytorch.org/whl/cpu
```

Train and preserve all six 0.5/1.0-second candidates:

```bash
PYTHONPATH=src:. .venv/bin/python -m demo_model.train \
  --sessions sessions \
  --store demo_model/artifacts \
  --window-seconds 0.5 \
  --window-seconds 1.0 \
  --epochs 20 \
  --seed 7
```

Compare the latest matching runs:

```bash
PYTHONPATH=src:. .venv/bin/python -m demo_model.compare \
  --store demo_model/artifacts \
  --latest-windows 0.5 1.0
```

Replay any candidate chronologically by its immutable path:

```bash
PYTHONPATH=src:. .venv/bin/python -m demo_model.replay \
  --model demo_model/artifacts/runs/RUN_ID/models/cnn/model.npz \
  --session sessions/20261007_040658_1
```

## Generated artifacts

`demo_model/artifacts/` is versioned so another checkout can load the same
checksum-verified models in Live and Session Review. Each completed run is
immutable evidence with this layout:

```text
artifacts/
├── index.json
├── aliases/
│   ├── latest-w0500ms.json
│   ├── latest-w1000ms.json
│   └── promoted.json              # only after an explicit promotion
├── comparisons/<comparison-id>.json
└── runs/<run-id>/
    ├── manifest.json
    ├── checksums.json
    ├── metrics.json
    ├── labels.csv
    ├── exclusions.csv
    ├── oof_predictions.csv
    └── models/
        ├── logistic/{model.npz,parameters.json}
        ├── mlp/{model.npz,parameters.json}
        └── cnn/{model.npz,parameters.json}
```

The initial six models are stored under:

- `runs/20261006T233642448113Z-w0500ms-e0020-s7-c0e7225a/models/`
- `runs/20261006T233821306212Z-w1000ms-e0020-s7-c0e7225a/models/`

Each model has its own source folder at `demo_model/architectures/<architecture>/`.
Its `parameters.json` records the architecture and default optimizer settings.
Each run's `models/<architecture>/parameters.json` records the settings used by
that run, the window size, seed, epochs, deployment threshold, and held-out
evaluation metrics. The run manifest points to both JSON and NPZ files, and
their checksums are verified before Session Review lists the model.

The 1-second CNN learning-rate search is recorded in
`demo_model/architectures/cnn/tuning_trials.json`. Five trials used the same
four-session holdout evaluation, 20 epochs, seed 7, batch size 64, and four
PyTorch threads. The selected learning rate is `0.002` with weight decay
`0.0001`; these defaults are in the CNN source `parameters.json`. This is a
small local comparison, so the held-out scores are useful for choosing among
these runs, not a promise of performance on new people or sessions.

`latest-*` aliases are conveniences and may advance after a successful run.
Training never changes `promoted.json`. Promote only after reviewing the
F1/walking false-trigger tradeoff:

```bash
PYTHONPATH=src:. .venv/bin/python -m demo_model.registry promote \
  --store demo_model/artifacts \
  --run-id RUN_ID \
  --architecture logistic
```

Rebuild the index from checksum-verified manifests after copying/restoring the
store:

```bash
PYTHONPATH=src:. .venv/bin/python -m demo_model.registry rebuild \
  --store demo_model/artifacts
```

An interrupted run remains outside the index under `runs/.staging/`; a later
successful run does not overwrite it or any completed run. Keep the entire
`demo_model/artifacts/` directory together to retain models, reports, aliases,
data/source fingerprints, environment versions, and checksums. The four demo
recordings under `sessions/` are also versioned, so another checkout can review
their waveforms and camera data without a separate copy.

Each run's selected architecture uses out-of-fold event F1, followed by
parameter count, NPZ size, and p95 inference latency. Choosing a promoted model
remains a human decision because event F1 and walking false-trigger rate trade
off. There is deliberately no automatic minimum quality gate.

## Dashboard model lifecycle

The server enumerates only complete runs that pass `manifest.json` and
`checksums.json` verification. Each artifact is addressed as
`<run-id>--<architecture>`; aliases do not change the identity displayed by the
dashboard. Enabling several artifacts creates one shared causal EXG
preprocessing subscription while preserving each artifact's window length,
threshold, and cooldown.

Session Review caches replay by exact `(session directory name, model ID)`.
Disabling and re-enabling the same model does not recompute an already cached
session result. Probability samples stay at inference timestamp `t`; accepted
trigger markers are displayed at `t+100 ms`. Review replays the final exported
models over sessions that were used by the current training experiment, so the
visualization must not be interpreted as held-out model performance; use the
stored outer-fold reports for that comparison.
