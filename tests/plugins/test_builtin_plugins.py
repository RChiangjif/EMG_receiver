import asyncio
import csv
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from emg_receiver.core.models import ExgBatch
from emg_receiver.plugins.base import PluginContext
from emg_receiver.plugins.builtin.camera.plugin import CameraFrame, CameraPlugin
from emg_receiver.plugins.builtin.emg_hand_state.plugin import EmgHandStatePlugin
from emg_receiver.plugins.builtin.mediapipe_gesture.plugin import (
    GestureObservation,
    MediaPipeGesturePlugin,
)
from emg_receiver.plugins.manager import PluginManager
from emg_receiver.runtime.event_bus import EventBus


class EmptyCapture:
    def isOpened(self):
        return True

    def read(self):
        return False, None

    def get(self, _property):
        return 30.0

    def release(self):
        self.released = True


class FakeVideoWriter:
    def __init__(self, path):
        self.path = Path(path)
        self.frames = 0

    def isOpened(self):
        return True

    def write(self, _frame):
        self.frames += 1

    def release(self):
        self.path.write_bytes(f"frames={self.frames}".encode())


class FakeRecognizer:
    def process(self, _frame, timestamp_ms):
        return GestureObservation(
            frame_id=timestamp_ms,
            timestamp_ns=timestamp_ms * 1_000_000,
            gesture="FIST",
            confidence=0.91,
            handedness="Right",
            hand_x=0.4,
            hand_y=0.6,
            landmarks_xyz=(0.1, 0.2, 0.3),
        )

    def close(self):
        self.closed = True


class FakeModel:
    def predict_proba(self, _window):
        return np.array([0.1, 0.9])


def exg_batch(first_counter: int, count: int, first_tick: int) -> ExgBatch:
    counters = np.array(
        [(first_counter - 1 + index) % 250 + 1 for index in range(count)],
        dtype=np.uint8,
    )
    return ExgBatch(
        sensor_ticks=np.arange(first_tick, first_tick + count, dtype=np.uint64),
        counters=counters,
        channels=np.vstack((np.ones(count), np.zeros((3, count)))),
        received_perf_ns=first_tick,
    )


class BuiltinPluginTests(unittest.IsolatedAsyncioTestCase):
    async def test_builtin_manifests_express_camera_dependency(self):
        root = Path(__file__).resolve().parents[2] / "src/emg_receiver/plugins/builtin"
        manager = PluginManager(root, EventBus())

        manifests = {item.id: item for item in manager.discover()}

        self.assertEqual(
            set(manifests),
            {"camera", "mediapipe_gesture", "emg_hand_state"},
        )
        self.assertEqual(manifests["mediapipe_gesture"].dependencies, ("camera",))

    async def test_camera_publishes_timestamped_preview_and_session_outputs(self):
        bus = EventBus()
        frames = bus.subscribe("camera.frames", capacity=1)
        previews = bus.subscribe("camera.preview", capacity=1)
        writers = []

        def writer_factory(path, *_args):
            writer = FakeVideoWriter(path)
            writers.append(writer)
            return writer

        plugin = CameraPlugin(
            capture_factory=lambda _source: EmptyCapture(),
            jpeg_encoder=lambda _frame: b"jpeg-data",
            video_writer_factory=writer_factory,
        )
        await plugin.start(PluginContext("camera", bus, {"source": 0}))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(directory=Path(directory))
            await plugin.on_session_start(session)
            plugin.process_frame(
                np.zeros((2, 3, 3), dtype=np.uint8),
                capture_perf_ns=100,
                capture_epoch_ns=200,
            )
            await plugin.on_session_stop(session)

            frame = await frames.get()
            self.assertEqual(frame.frame_id, 0)
            self.assertEqual(frame.capture_epoch_ns, 200)
            self.assertEqual(await previews.get(), b"jpeg-data")
            self.assertEqual(writers[0].frames, 1)
            self.assertTrue((Path(directory) / "camera/video.mp4").exists())
            with (Path(directory) / "camera/frames.csv").open(newline="") as source:
                rows = list(csv.reader(source))
            self.assertEqual(rows[1], ["0", "100", "200"])
        await plugin.stop()

    async def test_mediapipe_consumes_camera_and_records_timestamped_result(self):
        bus = EventBus()
        results = bus.subscribe("plugin.result.mediapipe_gesture", capacity=1)
        plugin = MediaPipeGesturePlugin(recognizer_factory=lambda _settings: FakeRecognizer())
        await plugin.start(PluginContext("mediapipe_gesture", bus))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(directory=Path(directory))
            await plugin.on_session_start(session)
            bus.publish(
                "camera.frames",
                CameraFrame(9, 10, 20_000_000, np.zeros((2, 2, 3), dtype=np.uint8)),
            )
            result = await asyncio.wait_for(results.get(), timeout=1)
            await plugin.on_session_stop(session)

            self.assertEqual(result["gesture"], "FIST")
            self.assertEqual(result["timestamp_ns"], 20_000_000)
            output = Path(directory) / "plugins/mediapipe_gesture/predictions.csv"
            self.assertIn("FIST", output.read_text())
        await plugin.stop()

    async def test_emg_model_resets_warmup_after_counter_gap_and_records_prediction(self):
        bus = EventBus()
        results = bus.subscribe("plugin.result.emg_hand_state", capacity=2)
        plugin = EmgHandStatePlugin(model=FakeModel())
        await plugin.start(PluginContext("emg_hand_state", bus))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(directory=Path(directory))
            await plugin.on_session_start(session)
            plugin.process_batch(exg_batch(1, 200, 1_000))
            plugin.process_batch(exg_batch(50, 249, 2_000))
            with self.assertRaises(asyncio.QueueEmpty):
                results.get_nowait()
            plugin.process_batch(exg_batch(49, 1, 2_249))
            result = await results.get()
            await plugin.on_session_stop(session)

            self.assertEqual(result["state"], "stone")
            self.assertEqual(result["sensor_tick"], 2_249)
            output = Path(directory) / "plugins/emg_hand_state/predictions.csv"
            self.assertIn("stone", output.read_text())
        await plugin.stop()


if __name__ == "__main__":
    unittest.main()
