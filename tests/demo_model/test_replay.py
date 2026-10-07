from pathlib import Path

import numpy as np

from demo_model.dataset import build_windows
from demo_model.labels import LabelResult
from demo_model.preprocessing import BASELINE_SAMPLES
from demo_model.replay import predict_session_series, replay_window_batches


PROJECT = Path(__file__).resolve().parents[2]


def test_replay_batches_select_the_same_windows_as_training_dataset():
    window_samples = 125
    sample_count = BASELINE_SAMPLES + window_samples + 40
    timestamps = np.arange(sample_count, dtype=np.int64) * 4_000_000
    counters = np.arange(sample_count, dtype=np.int64) % 250 + 1
    counters[BASELINE_SAMPLES + 12 :] = (
        np.arange(sample_count - BASELINE_SAMPLES - 12) + 80
    ) % 250 + 1
    rng = np.random.default_rng(23)
    filtered = rng.normal(size=(4, sample_count))
    filtered[0, BASELINE_SAMPLES + 20] = np.nan
    expected = build_windows(
        timestamps,
        counters,
        filtered,
        LabelResult((), (), (), (), ()),
        session_id="equivalence",
        window_samples=window_samples,
    )

    batches = list(replay_window_batches(
        timestamps,
        counters,
        filtered,
        window_samples=window_samples,
        batch_size=2,
    ))
    actual_timestamps = np.concatenate([batch[0] for batch in batches])
    actual_windows = np.concatenate([batch[1] for batch in batches])

    np.testing.assert_array_equal(actual_timestamps, expected.timestamps_ns)
    np.testing.assert_array_equal(actual_windows, expected.windows)


def test_prediction_series_uses_artifact_window_and_offsets_trigger_markers():
    model = next((PROJECT / "demo_model" / "artifacts" / "runs").glob("*-w0500ms-*/models/logistic/model.npz"))
    session = next(path for path in (PROJECT / "sessions").iterdir() if path.is_dir())

    result = predict_session_series(model, session)

    assert result["architecture"] == "logistic"
    assert result["window_samples"] == 125
    assert len(result["timestamps_ns"]) == len(result["rising_probabilities"])
    assert all(
        marker == trigger + 100_000_000
        for marker, trigger in zip(result["trigger_marker_timestamps_ns"], result["trigger_timestamps_ns"])
    )
