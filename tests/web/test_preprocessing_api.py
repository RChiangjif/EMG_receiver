import csv
import json

import numpy as np

from demo_model.preprocessing import preprocess_exg
from emg_receiver.preprocessing_view import PreprocessingViewService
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
            (-2 * SECOND_NS, True), (0, False), (3 * SECOND_NS, True),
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
    offsets = [-2 * SECOND_NS - 1, -2 * SECOND_NS, 0, 3 * SECOND_NS, 3 * SECOND_NS + 1]
    values = np.arange(20, dtype=float).reshape(4, 5)
    samples = write_samples(session, offsets, values)
    write_rises(session, [0])
    write_angles(session)
    original = {path: path.read_bytes() for path in session.rglob("*") if path.is_file()}

    with _client(tmp_path) as client:
        catalog = client.get("/api/v1/preprocessing/sessions").json()
        response = client.get("/api/v1/preprocessing/sessions/demo(walking)?pipeline=raw")

    assert catalog[0]["rise_count"] == 1
    assert response.status_code == 200
    payload = response.json()
    assert (payload["start_seconds"], payload["end_seconds"]) == (-2, 3)
    window, = payload["windows"]
    assert window["timestamp_ns"] == str(EPOCH_NS)
    assert window["time_s"] == [-2.0, 0.0, 3.0]
    assert window["hip_time_s"] == [-2.0, 0.0, 3.0]
    assert window["hip_angle"] == [90.0, None, 90.0]
    for index, channel in enumerate(CHANNELS):
        assert window["channels"][channel] == values[index, 1:4].tolist()
    assert all(path.read_bytes() == content for path, content in original.items())
    assert samples.is_file()


def test_processing_uses_full_session_history_and_existing_algorithms_before_slicing(tmp_path):
    session = _write_session(tmp_path, "demo", "completed", EPOCH_NS)
    offsets = np.arange(2251) * 4_000_000
    rng = np.random.default_rng(19)
    values = rng.normal(size=(4, len(offsets)))
    write_samples(session, offsets, values)
    write_rises(session, [6 * SECOND_NS])
    service = PreprocessingViewService(ReviewService(tmp_path))
    counters = np.arange(len(offsets)) % 250 + 1

    for pipeline in ("display_bandpass", "model"):
        result = service.load_session("demo", pipeline=pipeline, low_hz=10, high_hz=90)
        window, = result["windows"]
        expected = (
            LivePreviewFilter(sample_rate=250, channel_count=4, low_hz=10, high_hz=90).process(values)
            if pipeline == "display_bandpass" else preprocess_exg(values, counters)
        )
        visible = (offsets >= 4 * SECOND_NS) & (offsets <= 9 * SECOND_NS)
        for index, channel in enumerate(CHANNELS):
            actual = np.asarray([np.nan if value is None else value for value in window["channels"][channel]])
            np.testing.assert_allclose(actual, expected[index, visible], equal_nan=True)
        assert window["time_s"][0] == -2
        assert window["time_s"][-1] == 3
        json.dumps(result, allow_nan=False)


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
