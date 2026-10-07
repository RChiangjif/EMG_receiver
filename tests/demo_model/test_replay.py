from pathlib import Path

from demo_model.replay import predict_session_series


PROJECT = Path(__file__).resolve().parents[2]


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
