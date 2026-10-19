import asyncio
import math
from pathlib import Path
from types import SimpleNamespace
import unittest

from demo_model.labels import observation_from_row
from emg_receiver.plugins.base import PluginContext
from emg_receiver.plugins.builtin.mediapipe_hip_angle.plugin import HipAnglePlugin
from emg_receiver.plugins.builtin.mediapipe_body_state.plugin import MediaPipeBodyStatePlugin
from emg_receiver.plugins.builtin.mediapipe_body_state.recognizer import observation_from_result
from emg_receiver.plugins.manager import DependencyInUseError, PluginManager
from emg_receiver.runtime.event_bus import EventBus


def pose_result(left_angle, right_angle):
    def point(x=0.0, y=0.0, z=0.0):
        return SimpleNamespace(x=x, y=y, z=z, visibility=1.0, presence=1.0)

    world = [point() for _ in range(33)]
    for (shoulder, hip, knee, ankle), degrees in zip(
        ((11, 23, 25, 27), (12, 24, 26, 28)), (left_angle, right_angle),
    ):
        radians = math.radians(degrees)
        world[shoulder] = point(y=1.0)
        world[hip] = point()
        world[knee] = point(y=math.cos(radians), z=math.sin(radians))
        world[ankle] = point(y=2 * math.cos(radians), z=2 * math.sin(radians))
    return SimpleNamespace(
        pose_landmarks=[[point() for _ in range(33)]],
        pose_world_landmarks=[world],
    )


class HipAngleTests(unittest.IsolatedAsyncioTestCase):
    def test_live_world_angle_matches_existing_recorded_pose_calculation(self):
        for left, right in ((0, 0), (90, 90), (180, 180), (90, 180)):
            with self.subTest(left=left, right=right):
                result = pose_result(left, right)
                observation = observation_from_result(result, timestamp_ms=10)
                row = {"timestamp_ns": "10000000"}
                for index, landmark in enumerate(result.pose_world_landmarks[0]):
                    for axis in ("x", "y", "z"):
                        row[f"world_{index}_{axis}"] = str(getattr(landmark, axis))
                recorded = observation_from_row(row)
                self.assertAlmostEqual(observation.hip_angle, (left + right) / 2)
                self.assertAlmostEqual(observation.hip_angle, recorded.hip_angle)
                self.assertEqual(observation.state, "STANDING")
                self.assertAlmostEqual(observation.knee_angle, 180)

    def test_missing_pose_keeps_hip_angle_unknown(self):
        observation = observation_from_result(
            SimpleNamespace(pose_landmarks=[], pose_world_landmarks=[]), timestamp_ms=0,
        )
        self.assertIsNone(observation.as_payload()["hip_angle"])

    async def test_shared_body_result_reaches_hip_module_with_original_frame_timestamp(self):
        bus = EventBus()
        results = bus.subscribe("plugin.result.mediapipe_hip_angle")
        plugin = HipAnglePlugin()
        await plugin.start(PluginContext("mediapipe_hip_angle", bus))
        body = MediaPipeBodyStatePlugin()
        body._context = PluginContext("mediapipe_body_state", bus)
        frame = SimpleNamespace(frame_id=42, capture_epoch_ns=123_456_789)
        try:
            body._emit_observation(frame, observation_from_result(pose_result(90, 180), 0))
            result = await asyncio.wait_for(results.get(), timeout=1)
            self.assertEqual(result["frame_id"], 42)
            self.assertEqual(result["timestamp_ns"], 123_456_789)
            self.assertAlmostEqual(result["hip_angle"], 135)
            body._emit_observation(frame, observation_from_result(
                SimpleNamespace(pose_landmarks=[], pose_world_landmarks=[]), 1,
            ))
            self.assertIsNone((await asyncio.wait_for(results.get(), timeout=1))["hip_angle"])
        finally:
            await plugin.stop()
            results.close()
        self.assertFalse(bus.has_subscribers("plugin.result.mediapipe_body_state"))

    async def test_module_enable_reuses_body_and_camera_dependencies_and_stops_cleanly(self):
        class FakeDependency:
            async def start(self, _context):
                pass

            async def stop(self):
                pass

        bus = EventBus()
        root = Path(__file__).resolve().parents[2] / "src/emg_receiver/plugins/builtin"
        manager = PluginManager(root, bus)
        manager.discover()
        load_module = manager._load_module
        manager._load_module = lambda manifest: (
            load_module(manifest) if manifest.id == "mediapipe_hip_angle"
            else SimpleNamespace(create_plugin=FakeDependency)
        )
        await manager.enable("mediapipe_hip_angle")
        try:
            for plugin_id in ("camera", "mediapipe_body_state", "mediapipe_hip_angle"):
                self.assertEqual(manager.status(plugin_id).state, "running")
            with self.assertRaises(DependencyInUseError):
                await manager.disable("mediapipe_body_state")
            self.assertEqual(
                [manifest.id for manifest, _instance in manager.running_recording_plugins()],
                ["camera", "mediapipe_body_state"],
            )
        finally:
            for plugin_id in ("mediapipe_hip_angle", "mediapipe_body_state", "camera"):
                await manager.disable(plugin_id)
        self.assertFalse(bus.has_subscribers("plugin.result.mediapipe_body_state"))
