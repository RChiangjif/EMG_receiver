from __future__ import annotations

import csv
from pathlib import Path
import tempfile
import unittest

from demo_model.labels import (
    KNEE_STANDING_DEGREES,
    PoseObservation,
    derive_rise_labels,
    read_pose_observations,
)
from emg_receiver.plugins.builtin.mediapipe_body_state.recognizer import (
    STANDING_KNEE_ANGLE_DEGREES,
    body_state_from_knee_angle,
)


def test_deletion_matches_transition_when_recorded_and_review_onsets_differ():
    from demo_model.labels import apply_label_deletions, recorded_label_transitions
    from emg_receiver.body_labels import DEFAULT_LABEL_MODE

    values = [
        PoseObservation(0, "SITTING", 90, 0),
        PoseObservation(200_000_000, "SITTING", 90, 20),
        PoseObservation(500_000_000, "SITTING", 90, 60),
        PoseObservation(1_100_000_000, "STANDING", 180, 100),
        PoseObservation(2_200_000_000, "STANDING", 180, 180),
    ]
    assert recorded_label_transitions(values, DEFAULT_LABEL_MODE) == [(500_000_000, 1_100_000_000)]
    labels = derive_rise_labels(values)
    assert labels.rise_timestamps_ns == (200_000_000,)
    assert apply_label_deletions(labels, {}).rise_timestamps_ns == labels.rise_timestamps_ns
    edited = apply_label_deletions(labels, {"deleted_labels": [{
        "timestamp_ns": "500000000", "transition_ns": "1100000000",
    }]})
    assert edited.rise_timestamps_ns == ()
    assert edited.valid_transition_ns == ()
    assert edited.posture_change_ns == labels.posture_change_ns


SECOND = 1_000_000_000


def pose(timestamp_seconds: float, state: str, hip_angle: float | None = None):
    return PoseObservation(
        timestamp_ns=int(timestamp_seconds * SECOND),
        state=state,
        knee_angle=None if state == "UNKNOWN" else (90.0 if state == "SITTING" else 150.0),
        hip_angle=hip_angle,
    )


class CameraLabelTests(unittest.TestCase):
    def test_camera_and_training_share_the_exact_135_degree_boundary(self):
        self.assertEqual(KNEE_STANDING_DEGREES, STANDING_KNEE_ANGLE_DEGREES)
        self.assertEqual(body_state_from_knee_angle(134.999), "SITTING")
        self.assertEqual(body_state_from_knee_angle(135.0), "STANDING")

    def test_exact_one_second_runs_are_valid_and_earliest_minimum_is_onset(self):
        result = derive_rise_labels([
            pose(0.0, "SITTING", 100.0),
            pose(0.5, "SITTING", 60.0),
            pose(1.0, "STANDING", 60.0),
            pose(1.5, "STANDING", 120.0),
            pose(2.0, "STANDING", 170.0),
        ])

        self.assertEqual(result.valid_transition_ns, (SECOND,))
        self.assertEqual(result.rise_timestamps_ns, (SECOND // 2,))
        self.assertEqual(result.posture_change_ns, (SECOND,))
        self.assertEqual(result.invalid_intervals_ns, ())

    def test_unknown_breaks_continuous_pose_run(self):
        result = derive_rise_labels([
            pose(0.0, "SITTING", 100.0),
            pose(0.5, "UNKNOWN"),
            pose(0.75, "SITTING", 80.0),
            pose(1.5, "STANDING", 70.0),
            pose(2.5, "STANDING", 170.0),
        ])

        self.assertEqual(result.valid_transition_ns, ())
        self.assertEqual(
            result.invalid_intervals_ns,
            ((500_000_000, 2_500_000_000),),
        )

    def test_invalid_transition_intervals_are_merged(self):
        result = derive_rise_labels([
            pose(8.8, "SITTING", 80.0),
            pose(10.0, "STANDING", 100.0),
            pose(10.2, "SITTING", 80.0),
            pose(11.0, "STANDING", 100.0),
            pose(11.2, "SITTING", 80.0),
            pose(12.0, "STANDING", 100.0),
        ])

        self.assertEqual(
            result.invalid_intervals_ns,
            ((9 * SECOND, 13 * SECOND),),
        )

    def test_csv_world_landmarks_produce_existing_knee_and_hip_states(self):
        headers = ["frame_id", "timestamp_ns"]
        headers.extend(
            f"world_{index}_{component}"
            for index in (11, 12, 23, 24, 25, 26, 27, 28)
            for component in ("x", "y", "z")
        )
        row = {name: "0" for name in headers}
        row.update({"frame_id": "7", "timestamp_ns": "123"})
        for shoulder, hip, knee, ankle in ((11, 23, 25, 27), (12, 24, 26, 28)):
            row[f"world_{shoulder}_x"] = "-1"
            row[f"world_{hip}_x"] = "0"
            row[f"world_{knee}_x"] = "1"
            row[f"world_{ankle}_x"] = "2"

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "predictions.csv"
            with path.open("w", newline="", encoding="utf-8") as output:
                writer = csv.DictWriter(output, fieldnames=headers)
                writer.writeheader()
                writer.writerow(row)
                writer.writerow({"frame_id": "8", "timestamp_ns": "456"})
            observations = read_pose_observations(path)

        self.assertEqual(observations[0].state, "STANDING")
        self.assertAlmostEqual(observations[0].knee_angle, 180.0)
        self.assertAlmostEqual(observations[0].hip_angle, 180.0)
        self.assertEqual(observations[1].state, "UNKNOWN")
        self.assertIsNone(observations[1].knee_angle)


if __name__ == "__main__":
    unittest.main()


def test_sit_onset_is_first_hip_angle_below_160_within_1_5_seconds_before_sitting():
    from demo_model.labels import stand_to_sit_events

    ms = 1_000_000
    values = [
        PoseObservation(0, "STANDING", 170, 150),           # below 160 but > 1.5 s before
        PoseObservation(400 * ms, "STANDING", 170, 168),
        PoseObservation(600 * ms, "STANDING", 170, 158),    # first < 160 inside the lookback
        PoseObservation(800 * ms, "STANDING", 170, 165),
        PoseObservation(1_200 * ms, "STANDING", 170, 140),
        PoseObservation(2_000 * ms, "SITTING", 90, 100),    # transition
        PoseObservation(2_200 * ms, "SITTING", 90, 95),
    ]
    assert stand_to_sit_events(values) == [(600 * ms, 2_000 * ms)]


def test_sit_onset_bridges_short_pose_dropouts_and_falls_back_to_the_transition():
    from demo_model.labels import stand_to_sit_events

    ms = 1_000_000
    bridged = [
        PoseObservation(0, "STANDING", 170, 165),
        PoseObservation(500 * ms, "UNKNOWN", None, None),
        PoseObservation(900 * ms, "SITTING", 90, 120),
    ]
    assert stand_to_sit_events(bridged) == [(900 * ms, 900 * ms)]
    upright = [
        PoseObservation(0, "STANDING", 170, 170),
        PoseObservation(300 * ms, "SITTING", 130, 165),
    ]
    assert stand_to_sit_events(upright) == [(300 * ms, 300 * ms)]
    too_long = [
        PoseObservation(0, "STANDING", 170, 150),
        PoseObservation(800 * ms, "UNKNOWN", None, None),
        PoseObservation(1_600 * ms, "SITTING", 90, 120),
    ]
    assert stand_to_sit_events(too_long) == []
    rises_only = [PoseObservation(0, "SITTING", 90, 100), PoseObservation(ms, "STANDING", 170, 170)]
    assert stand_to_sit_events(rises_only) == []


def test_stairs_step_down_onset_is_first_hip_angle_below_165_within_0_7_seconds_before_bend_knee():
    from demo_model.labels import stand_to_sit_events
    from emg_receiver.body_labels import BEND_KNEE_TO_STAND

    ms = 1_000_000
    values = [
        PoseObservation(0, "BEND_KNEE", 90, 130),
        PoseObservation(1_000 * ms, "STANDING", 170, 150),  # below 165 but > 0.7 s before
        PoseObservation(1_400 * ms, "STANDING", 170, 168),
        PoseObservation(1_600 * ms, "STANDING", 170, 163),  # first < 165 inside the lookback
        PoseObservation(1_900 * ms, "STANDING", 160, 158),
        PoseObservation(2_000 * ms, "BEND_KNEE", 110, 140),  # step-down label
        PoseObservation(3_000 * ms, "STANDING", 170, 170),
        PoseObservation(3_300 * ms, "BEND_KNEE", 120, 166),  # never < 165: the label itself
    ]
    assert stand_to_sit_events(values, BEND_KNEE_TO_STAND) == [
        (1_600 * ms, 2_000 * ms), (3_300 * ms, 3_300 * ms),
    ]
    # The sit rule ignores BEND_KNEE, and the stairs rule ignores SITTING.
    assert stand_to_sit_events(values) == []
    sitting = [PoseObservation(0, "STANDING", 170, 150), PoseObservation(100 * ms, "SITTING", 90, 120)]
    assert stand_to_sit_events(sitting, BEND_KNEE_TO_STAND) == []
