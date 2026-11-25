import csv
import json
import math
from types import SimpleNamespace

import pytest

from demo_model.labels import (
    PoseObservation, apply_label_deletions, derive_rise_labels, observation_from_row,
    recorded_label_transitions,
)
from emg_receiver.body_labels import (
    BEND_KNEE, BEND_KNEE_TO_STAND, DEFAULT_LABEL_MODE, STANDING, UNKNOWN, bent_knee_state,
)
from emg_receiver.plugins.base import PluginContext
from emg_receiver.plugins.builtin.camera.plugin import CameraFrame
from emg_receiver.plugins.builtin.mediapipe_body_state.plugin import MediaPipeBodyStatePlugin
from emg_receiver.plugins.builtin.mediapipe_body_state.recognizer import observation_from_result
from emg_receiver.preprocessing_view import PreprocessingViewService
from emg_receiver.review import ReviewService
from emg_receiver.recording.sit_to_stand import BendKneeToStandingDetector
from emg_receiver.runtime.event_bus import EventBus
from tests.web.test_review_api import _write_session


EPOCH_NS = 1_791_318_000_000_000_000


def pose_result(left_angle, right_angle, hip_angle=180):
    world = [SimpleNamespace(x=0.0, y=0.0, z=0.0, visibility=1.0, presence=1.0) for _ in range(33)]
    for (shoulder, hip, knee, ankle), degrees in zip(
        ((11, 23, 25, 27), (12, 24, 26, 28)), (left_angle, right_angle),
    ):
        world[shoulder].x = math.sin(math.radians(hip_angle))
        world[shoulder].y = -math.cos(math.radians(hip_angle))
        world[knee].y = -1.0
        world[ankle].x = math.sin(math.radians(degrees))
        world[ankle].y = -1.0 + math.cos(math.radians(degrees))
    return SimpleNamespace(pose_landmarks=[world], pose_world_landmarks=[world])


@pytest.mark.parametrize("left,right,state,angle", [
    (170.0, 100.0, BEND_KNEE, 100.0),
    (100.0, 170.0, BEND_KNEE, 100.0),
    (130.0, 180.0, BEND_KNEE, 130.0),
    (180.0, 130.0, BEND_KNEE, 130.0),
    (130.001, 180.0, STANDING, 130.001),
    (180.0, 180.0, STANDING, 180.0),
    (None, 180.0, UNKNOWN, None),
])
def test_knee_mode_uses_the_more_bent_leg_and_strict_threshold(left, right, state, angle):
    assert bent_knee_state(left, right) == (state, angle)


def test_knee_onset_uses_inclusive_700_ms_knee_minimum_and_earliest_tie():
    # Hip angles point elsewhere: the stairs step-up onset follows the knee only.
    values = [
        PoseObservation(EPOCH_NS + offset, state, knee, hip)
        for offset, state, knee, hip in (
            (0, BEND_KNEE, 1, 100), (299_999_999, BEND_KNEE, 2, 100),
            (300_000_000, BEND_KNEE, 60, 170), (500_000_000, BEND_KNEE, 60, 10),
            (1_000_000_000, STANDING, 140, 5), (1_100_000_000, STANDING, 150, 1),
        )
    ]
    expected_onset = EPOCH_NS + 300_000_000
    transition = EPOCH_NS + 1_000_000_000
    assert recorded_label_transitions(values, BEND_KNEE_TO_STAND) == [(expected_onset, transition)]
    labels = derive_rise_labels(values, BEND_KNEE_TO_STAND)
    assert labels.rise_timestamps_ns == (expected_onset,)
    assert labels.valid_transition_ns == (transition,)
    assert apply_label_deletions(labels, {"deleted_labels": [{
        "timestamp_ns": str(transition), "transition_ns": str(transition),
    }]}).rise_timestamps_ns == ()


def test_knee_onset_accepts_transition_minimum_and_ignores_missing_knee_angles():
    detector = BendKneeToStandingDetector()
    assert detector.observe(0, BEND_KNEE, 1, 100) is None
    assert detector.observe(100_000_000, STANDING, 170, 60) == 100_000_000
    assert detector.observe(200_000_000, BEND_KNEE, 170, 40) is None
    assert detector.observe(300_000_000, UNKNOWN, None, None) is None
    assert detector.observe(400_000_000, STANDING, 170, 80) is None
    assert detector.observe(1_500_000_000, BEND_KNEE, 1, None) is None
    assert detector.observe(1_600_000_000, STANDING, 1, None) is None


def test_live_and_saved_pose_classification_match_and_original_mode_is_preserved():
    plugin = MediaPipeBodyStatePlugin()
    plugin._context = PluginContext("mediapipe_body_state", EventBus())
    for left, right in ((100, 170), (170, 100), (131, 170)):
        result = pose_result(left, right)
        raw = observation_from_result(result, 0)
        plugin.set_label_mode(BEND_KNEE_TO_STAND)
        live = plugin._emit_observation(CameraFrame(1, 0, EPOCH_NS, None), raw)
        row = {"timestamp_ns": str(EPOCH_NS)}
        for index, point in enumerate(result.pose_world_landmarks[0]):
            row.update({f"world_{index}_{axis}": str(getattr(point, axis)) for axis in ("x", "y", "z")})
        recorded = observation_from_row(row, BEND_KNEE_TO_STAND)
        assert live.state == recorded.state
        assert live.knee_angle == pytest.approx(min(left, right))
        assert live.knee_angle == pytest.approx(recorded.knee_angle)
        plugin.set_label_mode(DEFAULT_LABEL_MODE)
        original = plugin._emit_observation(CameraFrame(2, 1, EPOCH_NS + 1, None), raw)
        assert original.state == raw.state
        assert original.knee_angle == raw.knee_angle
        assert original.hip_angle == raw.hip_angle


@pytest.mark.asyncio
async def test_recording_review_and_preprocessing_share_knee_minimum_onsets(tmp_path):
    directory = _write_session(tmp_path, "stairs", "completed", EPOCH_NS)
    manifest = json.loads((directory / "session.json").read_text())
    manifest["settings"]["plugin_settings"] = {"mediapipe_body_state": {"label_mode": BEND_KNEE_TO_STAND}}
    (directory / "session.json").write_text(json.dumps(manifest))
    plugin = MediaPipeBodyStatePlugin(recognizer_factory=lambda _: SimpleNamespace(close=lambda: None))
    await plugin.start(PluginContext("mediapipe_body_state", EventBus(), {"label_mode": BEND_KNEE_TO_STAND}))
    session = SimpleNamespace(directory=directory, recording_started_perf_ns=0, recording_stopped_perf_ns=400_000_000)
    try:
        await plugin.on_session_start(session)
        for frame_id, (offset, angle, hip) in enumerate((
            (-50_000_000, 180, 1), (0, 100, 120), (50_000_000, 131, 150), (100_000_000, 180, 180),
            (150_000_000, 90, 160), (200_000_000, 131, 90), (250_000_000, 100, 100),
            (300_000_000, None, 0), (350_000_000, 180, 180),
        )):
            result = pose_result(angle, 170, hip) if angle is not None else SimpleNamespace(pose_landmarks=[])
            plugin._emit_observation(
                CameraFrame(frame_id, offset, EPOCH_NS + offset, None), observation_from_result(result, 0),
            )
        await plugin.on_session_stop(session)
    finally:
        await plugin.stop()
    expected = [EPOCH_NS, EPOCH_NS + 150_000_000]
    with (directory / "sit_to_stand.csv").open() as source:
        assert [int(row["timestamp_ns"]) for row in csv.DictReader(source)] == expected
    assert json.loads((directory / "plugins/mediapipe_body_state/summary.json").read_text()) == {
        "bend_knee_to_standing_count": 2,
    }
    review = ReviewService(tmp_path)
    loaded = review.load_session("stairs")
    assert loaded["label_mode"] == BEND_KNEE_TO_STAND
    assert loaded["rise_timestamps_ns"] == expected
    assert {item["state"] for item in loaded["body_timeline"]} == {BEND_KNEE, STANDING, UNKNOWN}
    preprocessing = PreprocessingViewService(review).load_session("stairs")
    assert preprocessing["event_label"] == "BEND KNEE → STANDING"
    assert [int(window["timestamp_ns"]) for window in preprocessing["windows"]] == expected
    service = PreprocessingViewService(review)
    assert service.delete_label("stairs", 1, expected[0])["remaining_count"] == 1
    assert review.load_session("stairs")["rise_timestamps_ns"] == expected[1:]
    assert [int(window["timestamp_ns"]) for window in service.load_session("stairs")["windows"]] == expected[1:]
    from demo_model.dataset import build_session_dataset
    assert build_session_dataset(directory).label_result.rise_timestamps_ns == tuple(expected[1:])
