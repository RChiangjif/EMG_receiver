import csv
import json

import numpy as np

from demo_model.preprocessing import preprocess_exg
from emg_receiver.preprocessing_view import PreprocessingViewService, _rolling_features, zero_phase_bandpass
from emg_receiver.review import ReviewService
from emg_receiver.web.waveform_stream import LivePreviewFilter
from tests.web.test_review_api import _client, _write_session


EPOCH_NS = 1_791_318_000_000_000_037
SECOND_NS = 1_000_000_000
CHANNELS = ("CH1", "CH2", "CH3", "CH4")


def write_samples(session, offsets, values):
    path = session / "exg/samples.csv"
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(("timestamp_ns", "sensor_tick", "counter", *CHANNELS))
        for index, offset in enumerate(offsets):
            writer.writerow((EPOCH_NS + int(offset), index, index % 250 + 1, *values[:, index]))
    return path


def write_rises(session, offsets):
    with (session / "sit_to_stand.csv").open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(("timestamp_ns",))
        writer.writerows((EPOCH_NS + offset,) for offset in offsets)


def write_angles(session):
    indices = (11, 12, 23, 24, 25, 26, 27, 28)
    fields = ["frame_id", "timestamp_ns"] + [
        f"world_{index}_{axis}" for index in indices for axis in ("x", "y", "z")
    ]
    path = session / "plugins/mediapipe_body_state/predictions.csv"
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.DictWriter(output, fieldnames=fields)
        writer.writeheader()
        for frame_id, (offset, detected) in enumerate((
            (-SECOND_NS, True), (0, False), (4 * SECOND_NS, True),
        )):
            row = {"frame_id": frame_id, "timestamp_ns": EPOCH_NS + offset}
            if detected:
                row.update({field: 0 for field in fields if field.startswith("world_")})
                for shoulder, knee, ankle in ((11, 25, 27), (12, 26, 28)):
                    row[f"world_{shoulder}_y"] = 1
                    row[f"world_{knee}_x"] = 1
                    row[f"world_{ankle}_x"] = 2
            writer.writerow(row)


def test_aligned_windows_use_saved_onsets_exact_bounds_and_original_pose_timestamps(tmp_path):
    session = _write_session(tmp_path, "demo(walking)", "completed", EPOCH_NS)
    offsets = [-SECOND_NS - 1, -SECOND_NS, 0, 4 * SECOND_NS, 4 * SECOND_NS + 1]
    values = np.arange(20, dtype=float).reshape(4, 5)
    samples = write_samples(session, offsets, values)
    write_rises(session, [0])
    write_angles(session)
    original = {path: path.read_bytes() for path in session.rglob("*") if path.is_file()}

    with _client(tmp_path) as client:
        catalog = client.get("/api/v1/preprocessing/sessions").json()
        response = client.get("/api/v1/preprocessing/sessions/demo(walking)?pipeline=raw")
        camera = client.get("/api/v1/review/sessions/demo(walking)/camera").json()
        review = client.get("/api/v1/review/sessions/demo(walking)").json()

    assert catalog[0]["rise_count"] == 1
    assert response.status_code == 200
    assert camera["camera_frames"] == review["camera_frames"]
    assert camera["body_timeline"] == review["body_timeline"]
    assert "exg" not in camera
    payload = response.json()
    assert (payload["start_seconds"], payload["end_seconds"]) == (-1, 4)
    assert payload["feature_window_seconds"] == 0.1
    assert payload["feature_window_samples"] == 25
    window, = payload["windows"]
    assert window["timestamp_ns"] == str(EPOCH_NS)
    assert window["time_s"] == [-1.0, 0.0, 4.0]
    assert window["hip_time_s"] == [-1.0, 0.0, 4.0]
    assert window["hip_angle"] == [90.0, None, 90.0]
    for index, channel in enumerate(CHANNELS):
        assert window["channels"][channel] == values[index, 1:4].tolist()
        for feature in ("mav", "rms", "rmc"):
            assert window["features"][feature][channel] == [None, None, None]
    assert all(path.read_bytes() == content for path, content in original.items())
    assert samples.is_file()


def test_processing_uses_full_session_history_and_existing_algorithms_before_slicing(tmp_path):
    session = _write_session(tmp_path, "demo", "completed", EPOCH_NS)
    offsets = np.arange(2501) * 4_000_000
    rng = np.random.default_rng(19)
    values = rng.normal(size=(4, len(offsets)))
    write_samples(session, offsets, values)
    write_rises(session, [6 * SECOND_NS])
    service = PreprocessingViewService(ReviewService(tmp_path))
    counters = np.arange(len(offsets)) % 250 + 1

    for pipeline in ("raw", "display_bandpass", "model"):
        result = service.load_session("demo", pipeline=pipeline, low_hz=10, high_hz=90)
        window, = result["windows"]
        expected = values
        if pipeline == "display_bandpass":
            expected = LivePreviewFilter(sample_rate=250, channel_count=4, low_hz=10, high_hz=90).process(values)
        elif pipeline == "model":
            expected = preprocess_exg(values, counters)
        history = np.lib.stride_tricks.sliding_window_view(expected, 25, axis=1)
        feature_values = {
            "mav": np.mean(np.abs(history), axis=-1),
            "rms": np.sqrt(np.mean(history ** 2, axis=-1)),
            "rmc": np.cbrt(np.mean(np.abs(history) ** 3, axis=-1)),
        }
        visible = (offsets >= 5 * SECOND_NS) & (offsets <= 10 * SECOND_NS)
        for index, channel in enumerate(CHANNELS):
            actual = np.asarray([np.nan if value is None else value for value in window["channels"][channel]])
            np.testing.assert_allclose(actual, expected[index, visible], equal_nan=True)
            for name, feature in feature_values.items():
                full = np.pad(feature[index], (24, 0), constant_values=np.nan)
                actual_feature = np.asarray([
                    np.nan if value is None else value for value in window["features"][name][channel]
                ])
                np.testing.assert_allclose(actual_feature, full[visible], equal_nan=True, atol=1e-12)
        assert window["time_s"][0] == -1
        assert window["time_s"][-1] == 4
        json.dumps(result, allow_nan=False)


def test_statistics_preserve_amplitude_and_leave_incomplete_windows_blank():
    values = np.asarray([
        np.full(80, 0.0002),
        np.tile([-0.0001, 0.0003], 40),
        np.full(80, -0.0002),
        np.linspace(-0.0003, 0.0003, 80),
    ])
    values[3, 30] = np.nan
    features = _rolling_features(values)
    history = np.lib.stride_tricks.sliding_window_view(values, 25, axis=1)
    expected = {
        "mav": np.mean(np.abs(history), axis=-1),
        "rms": np.sqrt(np.mean(history ** 2, axis=-1)),
        "rmc": np.cbrt(np.mean(np.abs(history) ** 3, axis=-1)),
    }
    for name, statistic in features.items():
        assert np.isnan(statistic[:, :24]).all()
        np.testing.assert_allclose(statistic[:, 24:], expected[name], equal_nan=True, atol=1e-11)
        assert np.isnan(statistic[3, 30:55]).all()
        assert np.isfinite(statistic[3, 55])


def test_empty_event_csv_keeps_session_visible_without_inventing_rises(tmp_path):
    session = _write_session(tmp_path, "walking", "completed", EPOCH_NS)
    write_rises(session, [])
    _write_session(tmp_path, "no-labels", "completed", EPOCH_NS - 1)
    with _client(tmp_path) as client:
        catalog = client.get("/api/v1/preprocessing/sessions").json()
        payload = client.get("/api/v1/preprocessing/sessions/walking").json()
        invalid = client.get("/api/v1/preprocessing/sessions/walking?pipeline=unknown")
    assert [(item["session_key"], item["rise_count"]) for item in catalog] == [("walking", 0)]
    assert payload["windows"] == []
    assert invalid.status_code == 422


def test_delete_one_label_persists_counts_and_preserves_recorded_sources(tmp_path):
    session = _write_session(tmp_path, "demo", "completed", EPOCH_NS)
    write_samples(session, np.arange(40) * 4_000_000, np.ones((4, 40)))
    write_rises(session, [0, 40_000_000])
    summary = session / "plugins/mediapipe_body_state/summary.json"
    summary.write_text(json.dumps({"sit_to_stand_count": 2, "other": "kept"}))
    original = {path: path.read_bytes() for path in session.rglob("*") if path.is_file()}
    with _client(tmp_path) as client:
        stale = client.delete(f"/api/v1/preprocessing/sessions/demo/labels/1?timestamp_ns={EPOCH_NS + 1}")
        assert stale.status_code == 409
        assert all(path.read_bytes() == content for path, content in original.items())
        response = client.delete(f"/api/v1/preprocessing/sessions/demo/labels/1?timestamp_ns={EPOCH_NS}")
        assert response.status_code == 200
        assert response.json()["remaining_count"] == 1
        remaining, = client.get("/api/v1/preprocessing/sessions/demo").json()["windows"]
        assert remaining["event_index"] == 1
        assert remaining["timestamp_ns"] == str(EPOCH_NS + 40_000_000)
        assert client.get("/api/v1/preprocessing/sessions").json()[0]["rise_count"] == 1
        assert client.delete(f"/api/v1/preprocessing/sessions/demo/labels/1?timestamp_ns={EPOCH_NS}").status_code == 409
        assert client.delete(f"/api/v1/preprocessing/sessions/demo/labels/9?timestamp_ns={EPOCH_NS}").status_code == 404
        assert client.delete(f"/api/v1/preprocessing/sessions/demo/labels/1?timestamp_ns={EPOCH_NS + 40_000_000}").status_code == 200
        assert client.get("/api/v1/preprocessing/sessions/demo").json()["windows"] == []
    mutable = {session / "session.json", session / "sit_to_stand.csv", summary}
    assert all(path.read_bytes() == content for path, content in original.items() if path not in mutable)
    assert json.loads(summary.read_text()) == {"sit_to_stand_count": 0, "other": "kept"}


def test_duplicate_onsets_delete_only_the_selected_transition(tmp_path, monkeypatch):
    from demo_model.labels import PoseObservation
    session = _write_session(tmp_path, "duplicate", "completed", EPOCH_NS)
    write_rises(session, [0, 0])
    observations = [
        PoseObservation(EPOCH_NS, "SITTING", 90, 60),
        PoseObservation(EPOCH_NS + 100_000_000, "STANDING", 180, 80),
        PoseObservation(EPOCH_NS + 200_000_000, "SITTING", 90, 90),
        PoseObservation(EPOCH_NS + 300_000_000, "STANDING", 180, 100),
    ]
    monkeypatch.setattr("emg_receiver.preprocessing_view.read_pose_observations", lambda *_: observations)
    service = PreprocessingViewService(ReviewService(tmp_path))
    assert service.delete_label("duplicate", 2, EPOCH_NS)["remaining_count"] == 1
    manifest = json.loads((session / "session.json").read_text())
    assert manifest["deleted_labels"] == [{"timestamp_ns": str(EPOCH_NS), "transition_ns": str(EPOCH_NS + 300_000_000)}]
    assert service.delete_label("duplicate", 1, EPOCH_NS)["remaining_count"] == 0
    manifest = json.loads((session / "session.json").read_text())
    assert manifest["deleted_labels"][1]["transition_ns"] == str(EPOCH_NS + 100_000_000)


def _sit_observations():
    from demo_model.labels import PoseObservation
    ms = 1_000_000
    return [
        PoseObservation(EPOCH_NS + 1_000 * ms, "STANDING", 170, 170),
        PoseObservation(EPOCH_NS + 1_500 * ms, "STANDING", 170, 155),
        PoseObservation(EPOCH_NS + 2_000 * ms, "SITTING", 90, 110),
        PoseObservation(EPOCH_NS + 4_000 * ms, "STANDING", 170, 170),
        PoseObservation(EPOCH_NS + 5_000 * ms, "STANDING", 170, 168),
        PoseObservation(EPOCH_NS + 5_400 * ms, "SITTING", 90, 120),
    ]


def test_sit_windows_align_on_hip_onset_and_report_the_sitting_transition(tmp_path, monkeypatch):
    session = _write_session(tmp_path, "sit", "completed", EPOCH_NS)
    offsets = np.arange(2_501) * 4_000_000
    values = np.random.default_rng(3).normal(size=(4, len(offsets)))
    write_samples(session, offsets, values)
    write_rises(session, [3 * SECOND_NS])
    monkeypatch.setattr("emg_receiver.preprocessing_view.read_pose_observations", lambda *_: _sit_observations())
    with _client(tmp_path) as client:
        catalog = client.get("/api/v1/preprocessing/sessions").json()
        rise = client.get("/api/v1/preprocessing/sessions/sit").json()
        sit = client.get("/api/v1/preprocessing/sessions/sit?event=sit&pipeline=erp_bandpass").json()
        invalid = client.get("/api/v1/preprocessing/sessions/sit?event=jump")
    assert (catalog[0]["rise_count"], catalog[0]["sit_count"]) == (1, 2)
    assert rise["event"] == "rise" and rise["windows"][0]["transition_s"] is None
    assert rise["onset_hip_degrees"] is None and rise["transition_label"] is None
    assert (sit["event"], sit["event_label"], sit["onset_hip_degrees"]) == ("sit", "SIT", 160.0)
    assert sit["transition_label"] == "SITTING"
    assert catalog[0]["label_mode"] == "sit_to_stand"
    assert sit["windows"][0]["knee_angle"] == [170, 170, 90, 170, 170, 90]
    assert [window["timestamp_ns"] for window in sit["windows"]] == [
        str(EPOCH_NS + 1_500_000_000), str(EPOCH_NS + 5_400_000_000),
    ]
    assert [window["transition_s"] for window in sit["windows"]] == [0.5, 0.0]
    expected = zero_phase_bandpass(values, 4.0, 40.0)
    first = sit["windows"][0]
    visible = (offsets >= 500_000_000) & (offsets <= 5_500_000_000)
    for index, channel in enumerate(CHANNELS):
        np.testing.assert_allclose(first["channels"][channel], expected[index, visible])
    assert invalid.status_code == 422


def test_deleting_a_sit_label_is_persisted_without_touching_rises(tmp_path, monkeypatch):
    session = _write_session(tmp_path, "sit", "completed", EPOCH_NS)
    write_samples(session, np.arange(40) * 4_000_000, np.ones((4, 40)))
    write_rises(session, [0])
    rises = (session / "sit_to_stand.csv").read_bytes()
    monkeypatch.setattr("emg_receiver.preprocessing_view.read_pose_observations", lambda *_: _sit_observations())
    first = EPOCH_NS + 1_500_000_000
    with _client(tmp_path) as client:
        stale = client.delete(f"/api/v1/preprocessing/sessions/sit/labels/1?timestamp_ns={first + 1}&event=sit")
        response = client.delete(f"/api/v1/preprocessing/sessions/sit/labels/1?timestamp_ns={first}&event=sit")
        remaining = client.get("/api/v1/preprocessing/sessions/sit?event=sit").json()["windows"]
        catalog = client.get("/api/v1/preprocessing/sessions").json()
    assert stale.status_code == 409
    assert response.status_code == 200
    assert response.json() == {
        "session_key": "sit", "event": "sit", "event_index": 1,
        "timestamp_ns": str(first), "remaining_count": 1,
    }
    assert [(window["event_index"], window["timestamp_ns"]) for window in remaining] == [
        (1, str(EPOCH_NS + 5_400_000_000)),
    ]
    assert (catalog[0]["rise_count"], catalog[0]["sit_count"]) == (1, 1)
    manifest = json.loads((session / "session.json").read_text())
    assert manifest["deleted_sit_labels"] == [{"timestamp_ns": str(first), "transition_ns": str(EPOCH_NS + 2_000_000_000)}]
    assert "deleted_labels" not in manifest
    assert (session / "sit_to_stand.csv").read_bytes() == rises


def _stairs_observations():
    from demo_model.labels import PoseObservation
    ms = 1_000_000
    return [
        PoseObservation(EPOCH_NS + 1_000 * ms, "STANDING", 170, 172),
        PoseObservation(EPOCH_NS + 1_500 * ms, "STANDING", 165, 163),
        PoseObservation(EPOCH_NS + 1_700 * ms, "STANDING", 150, 158),
        PoseObservation(EPOCH_NS + 1_900 * ms, "BEND_KNEE", 110, 140),
        PoseObservation(EPOCH_NS + 4_000 * ms, "BEND_KNEE", 90, 135),
        PoseObservation(EPOCH_NS + 4_300 * ms, "STANDING", 140, 160),
    ]


def test_stairs_sessions_expose_step_down_windows_on_the_hip_threshold(tmp_path, monkeypatch):
    session = _write_session(tmp_path, "stairs", "completed", EPOCH_NS)
    manifest = json.loads((session / "session.json").read_text())
    manifest["settings"]["plugin_settings"] = {"mediapipe_body_state": {"label_mode": "bend_knee_to_stand"}}
    (session / "session.json").write_text(json.dumps(manifest))
    write_samples(session, np.arange(2_501) * 4_000_000, np.zeros((4, 2_501)))
    write_rises(session, [4 * SECOND_NS])
    monkeypatch.setattr("emg_receiver.preprocessing_view.read_pose_observations", lambda *_: _stairs_observations())
    with _client(tmp_path) as client:
        catalog = client.get("/api/v1/preprocessing/sessions").json()
        up = client.get("/api/v1/preprocessing/sessions/stairs").json()
        down = client.get("/api/v1/preprocessing/sessions/stairs?event=sit").json()
    assert (catalog[0]["label_mode"], catalog[0]["rise_count"], catalog[0]["sit_count"]) == (
        "bend_knee_to_stand", 1, 1,
    )
    assert (up["event_label"], up["transition_label"]) == ("BEND KNEE → STANDING", None)
    assert (down["event_label"], down["onset_hip_degrees"], down["transition_label"]) == (
        "STANDING → BEND KNEE", 165.0, "BEND KNEE",
    )
    assert [window["timestamp_ns"] for window in down["windows"]] == [str(EPOCH_NS + 1_500_000_000)]
    assert down["windows"][0]["transition_s"] == 0.4
