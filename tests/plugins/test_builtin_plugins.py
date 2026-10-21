import asyncio
import csv
import json
import tempfile
import threading
import time
import sys
import unittest
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import patch

import numpy as np

from emg_receiver.core.models import ExgBatch, IndexedExgBatch
from emg_receiver.plugins.base import PluginContext
from emg_receiver.plugins.builtin.camera.plugin import (
    CameraFrame,
    CameraPlugin,
    resolve_camera_source,
)
from emg_receiver.plugins.builtin.emg_hand_state.plugin import EmgHandStatePlugin
from emg_receiver.plugins.builtin.mediapipe_body_state.plugin import (
    BodyStateObservation,
    MediaPipeBodyStatePlugin,
)
from emg_receiver.plugins.builtin.mediapipe_body_state import recognizer as body_recognizer
from emg_receiver.plugins.builtin.mediapipe_body_state.recognizer import (
    MediaPipePoseRecognizer,
    observation_from_result as body_observation_from_result,
)
from emg_receiver.plugins.builtin.mediapipe_gesture.plugin import (
    GestureObservation,
    MediaPipeGesturePlugin,
)
from emg_receiver.plugins.builtin.mediapipe_gesture.recognizer import (
    observation_from_result,
)
from emg_receiver.plugins.manager import PluginManager
from emg_receiver.runtime.event_bus import EventBus


class EmptyCapture:
    def __init__(self):
        self.set_calls = []
        self.released = False

    def isOpened(self):
        return True

    def read(self):
        return False, None

    def get(self, _property):
        return 30.0

    def set(self, property_id, value):
        self.set_calls.append((property_id, value))
        return True

    def release(self):
        self.released = True


class OneFrameCapture(EmptyCapture):
    def __init__(self):
        super().__init__()
        self.frames = [np.zeros((2, 3, 3), dtype=np.uint8)]

    def read(self):
        if self.frames:
            return True, self.frames.pop(0)
        return False, None


class BlockingCapture(EmptyCapture):
    def __init__(self):
        super().__init__()
        self.first_frame = True
        self.blocking_read_started = threading.Event()
        self.read_released = threading.Event()

    def read(self):
        if self.first_frame:
            self.first_frame = False
            return True, np.zeros((2, 3, 3), dtype=np.uint8)
        self.blocking_read_started.set()
        self.read_released.wait()
        return False, None

    def release(self):
        super().release()
        self.read_released.set()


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
    def __init__(self):
        self.process_thread_id = None

    def process(self, _frame, timestamp_ms):
        self.process_thread_id = threading.get_ident()
        return GestureObservation(
            frame_id=timestamp_ms,
            timestamp_ns=timestamp_ms * 1_000_000,
            gesture="FIST",
            confidence=0.91,
            hand_detected=True,
            handedness="Right",
            handedness_score=0.87,
            hand_x=0.4,
            hand_y=0.6,
            landmarks_xyz=(0.1, 0.2, 0.3),
        )

    def close(self):
        self.closed = True


class SlowRecognizer(FakeRecognizer):
    def __init__(self):
        super().__init__()
        self.started = threading.Event()
        self.finished = threading.Event()
        self.closed_before_finished = False

    def process(self, frame, timestamp_ms):
        self.started.set()
        time.sleep(0.05)
        observation = super().process(frame, timestamp_ms)
        self.finished.set()
        return observation

    def close(self):
        self.closed_before_finished = not self.finished.is_set()
        super().close()


class FakeBodyRecognizer:
    def process(self, _frame, timestamp_ms):
        return BodyStateObservation(
            frame_id=timestamp_ms,
            timestamp_ns=0,
            state="SITTING",
            pose_detected=True,
            knee_angle=92.5,
            landmarks_xyz=(0.1, 0.2, 0.3),
            pose_landmarks=tuple(float(index) for index in range(33 * 5)),
            pose_world_landmarks=tuple(float(index + 1000) for index in range(33 * 5)),
        )

    def close(self):
        self.closed = True


class SlowBodyRecognizer(FakeBodyRecognizer):
    def __init__(self):
        self.started = threading.Event()
        self.finished = threading.Event()
        self.closed_before_finished = False

    def process(self, frame, timestamp_ms):
        self.started.set()
        time.sleep(0.05)
        observation = super().process(frame, timestamp_ms)
        self.finished.set()
        return observation

    def close(self):
        self.closed_before_finished = not self.finished.is_set()
        super().close()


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
    def setUp(self):
        cameras = patch(
            "emg_receiver.plugins.builtin.camera.plugin.macos_camera_names",
            return_value=("FaceTime HD Camera",),
        )
        cameras.start()
        self.addCleanup(cameras.stop)

    async def test_builtin_manifests_express_camera_dependency(self):
        root = Path(__file__).resolve().parents[2] / "src/emg_receiver/plugins/builtin"
        manager = PluginManager(root, EventBus())

        manifests = {item.id: item for item in manager.discover()}

        self.assertEqual(
            set(manifests),
            {
                "baseline",
                "camera",
                "mediapipe_body_state",
                "mediapipe_gesture",
                "emg_hand_state",
                "mediapipe_hip_angle",
            },
        )
        self.assertEqual(manifests["mediapipe_gesture"].dependencies, ("camera",))
        self.assertEqual(manifests["mediapipe_hip_angle"].dependencies, ("mediapipe_body_state",))
        self.assertFalse(manifests["mediapipe_hip_angle"].supports_recording)
        self.assertEqual(
            manifests["mediapipe_body_state"].dependencies,
            ("camera",),
        )
        self.assertEqual(
            manifests["mediapipe_body_state"].settings_schema["confidence"]["default"],
            0.7,
        )

    def test_body_state_defaults_all_mediapipe_confidence_thresholds_to_seventy_percent(self):
        captured = {}

        class FakePoseLandmarkerOptions:
            def __init__(self, **options):
                captured.update(options)

        class FakePoseLandmarker:
            @staticmethod
            def create_from_options(_options):
                return SimpleNamespace(close=lambda: None)

        vision = ModuleType("mediapipe.tasks.python.vision")
        vision.RunningMode = SimpleNamespace(VIDEO="VIDEO")
        vision.PoseLandmarkerOptions = FakePoseLandmarkerOptions
        vision.PoseLandmarker = FakePoseLandmarker
        python_module = ModuleType("mediapipe.tasks.python")
        python_module.BaseOptions = lambda **options: options
        python_module.vision = vision
        tasks = ModuleType("mediapipe.tasks")
        tasks.python = python_module
        mediapipe = ModuleType("mediapipe")
        mediapipe.tasks = tasks

        with patch.dict(sys.modules, {
            "mediapipe": mediapipe,
            "mediapipe.tasks": tasks,
            "mediapipe.tasks.python": python_module,
            "mediapipe.tasks.python.vision": vision,
        }):
            recognizer = MediaPipePoseRecognizer({})
            recognizer.close()

        self.assertEqual(captured["min_pose_detection_confidence"], 0.7)
        self.assertEqual(captured["min_pose_presence_confidence"], 0.7)
        self.assertEqual(captured["min_tracking_confidence"], 0.7)

    async def test_camera_publishes_timestamped_preview_and_session_outputs(self):
        bus = EventBus()
        frames = bus.subscribe("camera.frames", capacity=1)
        previews = bus.subscribe("camera.preview", capacity=1)
        writers = []

        def writer_factory(path, *_args):
            writer = FakeVideoWriter(path)
            writers.append(writer)
            return writer

        capture = OneFrameCapture()
        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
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
            self.assertEqual(frame.frame_id, 1)
            self.assertEqual(frame.capture_epoch_ns, 200)
            self.assertEqual(await previews.get(), b"jpeg-data")
            self.assertEqual(writers[0].frames, 1)
            self.assertTrue((Path(directory) / "camera/video.mp4").exists())
            with (Path(directory) / "camera/frames.csv").open(newline="") as source:
                rows = list(csv.reader(source))
            self.assertEqual(
                rows[0],
                ["frame_id", "capture_perf_ns", "timestamp_ns", "timestamp_iso"],
            )
            self.assertEqual(rows[1][:3], ["1", "100", "200"])
            self.assertTrue(rows[1][3].endswith("+00:00"))
        await plugin.stop()

    async def test_camera_encodes_preview_only_while_a_preview_client_is_subscribed(self):
        bus = EventBus()
        capture = BlockingCapture()
        encoded = []
        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
            jpeg_encoder=lambda _frame: encoded.append("jpeg") or b"jpeg-data",
        )
        await plugin.start(PluginContext("camera", bus, {"source": 0}))
        self.assertEqual(encoded, [])

        previews = bus.subscribe("camera.preview", capacity=1)
        plugin.process_frame(np.zeros((2, 3, 3), dtype=np.uint8))

        self.assertEqual(await previews.get(), b"jpeg-data")
        self.assertEqual(encoded, ["jpeg"])
        previews.close()
        await plugin.stop()

    async def test_camera_preview_encoding_does_not_run_on_the_asyncio_thread(self):
        bus = EventBus()
        previews = bus.subscribe("camera.preview", capacity=1)
        capture = BlockingCapture()
        encoder_threads = []

        def encode(_frame):
            encoder_threads.append(threading.get_ident())
            return b"jpeg-data"

        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
            jpeg_encoder=encode,
        )
        asyncio_thread = threading.get_ident()
        await plugin.start(PluginContext("camera", bus, {"source": 0}))

        self.assertEqual(await previews.get(), b"jpeg-data")
        self.assertNotEqual(encoder_threads[0], asyncio_thread)
        previews.close()
        await plugin.stop()

    async def test_camera_stop_releases_blocking_capture_before_waiting_for_task(self):
        capture = BlockingCapture()
        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
            jpeg_encoder=lambda _frame: b"jpeg-data",
        )
        await plugin.start(PluginContext("camera", EventBus(), {"source": 0}))
        started = await asyncio.to_thread(capture.blocking_read_started.wait, 1)
        self.assertTrue(started)

        try:
            await asyncio.wait_for(plugin.stop(), timeout=0.2)
        except asyncio.TimeoutError:
            self.fail("camera stop waited forever for a blocking capture read")
        finally:
            capture.release()

        self.assertTrue(capture.released)

    async def test_camera_records_only_while_shared_session_window_is_active(self):
        writers = []

        def writer_factory(path, *_args):
            writer = FakeVideoWriter(path)
            writers.append(writer)
            return writer

        plugin = CameraPlugin(
            capture_factory=lambda *_args: OneFrameCapture(),
            jpeg_encoder=lambda _frame: b"jpeg-data",
            video_writer_factory=writer_factory,
        )
        await plugin.start(PluginContext("camera", EventBus(), {"source": 0}))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(
                directory=Path(directory),
                recording_active=False,
                recording_started_perf_ns=100,
                recording_stopped_perf_ns=None,
            )
            await plugin.on_session_start(session)
            frame = np.zeros((2, 3, 3), dtype=np.uint8)

            plugin.process_frame(frame, capture_perf_ns=90, capture_epoch_ns=900)
            session.recording_active = True
            plugin.process_frame(frame, capture_perf_ns=110, capture_epoch_ns=1_100)
            session.recording_active = False
            session.recording_stopped_perf_ns = 120
            plugin.process_frame(frame, capture_perf_ns=130, capture_epoch_ns=1_300)
            await plugin.on_session_stop(session)

            self.assertEqual(writers[0].frames, 1)
            with (Path(directory) / "camera/frames.csv").open(newline="") as source:
                rows = list(csv.reader(source))
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[1][:3], ["2", "110", "1100"])
            metadata = json.loads((Path(directory) / "camera/timing.json").read_text())
            self.assertEqual(metadata["recording_started_perf_ns"], 100)
            self.assertEqual(metadata["recording_stopped_perf_ns"], 120)

        await plugin.stop()

    async def test_camera_applies_legacy_capture_settings_before_first_frame(self):
        import cv2

        capture = OneFrameCapture()
        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
            jpeg_encoder=lambda _frame: b"jpeg-data",
        )

        await plugin.start(
            PluginContext(
                "camera",
                EventBus(),
                {
                    "source": "/dev/video0",
                    "fourcc": "MJPG",
                    "width": 640,
                    "height": 480,
                    "fps": 30,
                    "buffer_size": 2,
                },
            )
        )

        self.assertEqual(
            capture.set_calls,
            [
                (cv2.CAP_PROP_FOURCC, cv2.VideoWriter_fourcc(*"MJPG")),
                (cv2.CAP_PROP_FRAME_WIDTH, 640),
                (cv2.CAP_PROP_FRAME_HEIGHT, 480),
                (cv2.CAP_PROP_FPS, 30),
                (cv2.CAP_PROP_BUFFERSIZE, 2),
            ],
        )
        await plugin.stop()

    async def test_camera_publishes_live_fps_and_frame_dimensions(self):
        bus = EventBus()
        statuses = bus.subscribe("camera.status", capacity=1)
        capture = OneFrameCapture()
        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
            jpeg_encoder=lambda _frame: b"jpeg-data",
        )
        await plugin.start(PluginContext("camera", bus, {"source": 0}))
        started_ns = time.perf_counter_ns()

        plugin.process_frame(
            np.zeros((480, 640, 3), dtype=np.uint8),
            capture_perf_ns=started_ns,
            capture_epoch_ns=1,
        )
        plugin.process_frame(
            np.zeros((480, 640, 3), dtype=np.uint8),
            capture_perf_ns=started_ns + 1_000_000_000,
            capture_epoch_ns=2,
        )
        status = statuses.get_nowait()

        self.assertGreater(status["fps"], 0)
        self.assertEqual(status["width"], 640)
        self.assertEqual(status["height"], 480)
        await plugin.stop()

    async def test_camera_records_negotiated_settings_and_uses_actual_fps(self):
        import cv2

        class NegotiatedCapture(OneFrameCapture):
            def get(self, property_id):
                return {
                    cv2.CAP_PROP_FRAME_WIDTH: 1280,
                    cv2.CAP_PROP_FRAME_HEIGHT: 720,
                    cv2.CAP_PROP_FPS: 29.97,
                    cv2.CAP_PROP_FOURCC: cv2.VideoWriter_fourcc(*"MJPG"),
                }.get(property_id, 0)

        writer_calls = []

        def writer_factory(path, width, height, fps):
            writer_calls.append((width, height, fps))
            return FakeVideoWriter(path)

        bus = EventBus()
        statuses = bus.subscribe("camera.status", capacity=8)
        plugin = CameraPlugin(
            capture_factory=lambda *_args: NegotiatedCapture(),
            jpeg_encoder=lambda _frame: b"jpeg-data",
            video_writer_factory=writer_factory,
        )
        await plugin.start(
            PluginContext(
                "camera",
                bus,
                {"width": 640, "height": 480, "fps": 30, "fourcc": "MJPG"},
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(directory=Path(directory))
            await plugin.on_session_start(session)
            plugin.process_frame(
                np.zeros((720, 1280, 3), dtype=np.uint8),
                capture_perf_ns=1_000_000_000,
                capture_epoch_ns=2_000_000_000,
            )
            await plugin.on_session_stop(session)

            status = statuses.get_nowait()
            self.assertEqual(status["requested"]["width"], 640)
            self.assertEqual(status["negotiated"]["width"], 1280)
            self.assertEqual(status["negotiated"]["codec"], "MJPG")
            self.assertEqual(writer_calls, [(1280, 720, 29.97)])
            camera_dir = Path(directory) / "camera"
            metadata = json.loads((camera_dir / "timing.json").read_text())
            self.assertEqual(metadata["negotiated"]["fps"], 29.97)
            with (camera_dir / "frames.csv").open(newline="") as source:
                rows = list(csv.reader(source))
            self.assertEqual(rows[0][-1], "timestamp_iso")
            self.assertRegex(rows[1][-1], r"^1970-01-01T00:00:02")
        await plugin.stop()

    async def test_camera_does_not_start_until_first_frame_is_available(self):
        capture = EmptyCapture()
        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
            jpeg_encoder=lambda _frame: b"jpeg-data",
        )

        with self.assertRaisesRegex(RuntimeError, "first frame"):
            await plugin.start(PluginContext("camera", EventBus(), {"source": 0}))

        self.assertTrue(capture.released)

    async def test_camera_can_preserve_legacy_mirrored_preview_setting(self):
        bus = EventBus()
        frames = bus.subscribe("camera.frames", capacity=1)
        capture = OneFrameCapture()
        capture.frames = [
            np.asarray([[[1, 1, 1], [2, 2, 2]]], dtype=np.uint8)
        ]
        plugin = CameraPlugin(
            capture_factory=lambda *_args: capture,
            jpeg_encoder=lambda _frame: b"jpeg-data",
        )

        await plugin.start(
            PluginContext("camera", bus, {"source": 0, "mirror": True})
        )
        frame = await frames.get()

        np.testing.assert_array_equal(
            frame.bgr,
            np.asarray([[[2, 2, 2], [1, 1, 1]]], dtype=np.uint8),
        )
        await plugin.stop()

    def test_camera_open_prefers_v4l2_and_falls_back_to_default_backend(self):
        from emg_receiver.plugins.builtin.camera.plugin import open_camera_capture

        closed = SimpleNamespace(isOpened=lambda: False, release=lambda: None)
        opened = SimpleNamespace(isOpened=lambda: True)
        calls = []

        def factory(*args):
            calls.append(args)
            return closed if len(args) == 2 else opened

        capture = open_camera_capture("/dev/video0", factory, preferred_backend=200)

        self.assertIs(capture, opened)
        self.assertEqual(calls, [("/dev/video0", 200), ("/dev/video0",)])

    def test_macos_builtin_camera_skips_iphone_continuity_camera(self):
        source = resolve_camera_source(
            "mac_builtin",
            system="Darwin",
            macos_devices=("Ray's iPhone Camera", "FaceTime HD相機"),
        )

        self.assertEqual(source, 1)

    def test_macos_builtin_camera_fails_closed_when_only_iphone_is_available(self):
        with self.assertRaisesRegex(RuntimeError, "refusing to use iPhone"):
            resolve_camera_source(
                "mac_builtin",
                system="Darwin",
                macos_devices=("Ray's iPhone Camera",),
            )

    def test_macos_builtin_camera_source_is_rejected_on_other_platforms(self):
        with self.assertRaisesRegex(RuntimeError, "only available on macOS"):
            resolve_camera_source("mac_builtin", system="Linux")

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
            self.assertTrue(result["hand_detected"])
            self.assertEqual(result["handedness_score"], 0.87)
            self.assertEqual(result["timestamp_ns"], 20_000_000)
            output = Path(directory) / "plugins/mediapipe_gesture/predictions.csv"
            self.assertIn("FIST", output.read_text())
            compatibility = (
                Path(directory)
                / "plugins/mediapipe_gesture/predictions_20hz.csv"
            )
            self.assertTrue(compatibility.exists())
        await plugin.stop()

    async def test_mediapipe_reports_inference_fps_and_writes_20hz_export(self):
        bus = EventBus()
        statuses = bus.subscribe("mediapipe.status", capacity=8)
        plugin = MediaPipeGesturePlugin(recognizer_factory=lambda _settings: FakeRecognizer())
        await plugin.start(PluginContext("mediapipe_gesture", bus))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(directory=Path(directory))
            await plugin.on_session_start(session)
            plugin.process_frame(
                CameraFrame(1, 1_000_000_000, 2_000_000_000,
                            np.zeros((2, 2, 3), dtype=np.uint8))
            )
            plugin.process_frame(
                CameraFrame(2, 1_100_000_000, 2_100_000_000,
                            np.zeros((2, 2, 3), dtype=np.uint8))
            )
            await plugin.on_session_stop(session)

            status = statuses.get_nowait()
            self.assertIn("inference_fps", status)
            self.assertEqual(status["hand_count"], 1)
            output = (
                Path(directory)
                / "plugins/mediapipe_gesture/predictions_20hz.csv"
            )
            with output.open(newline="") as source:
                rows = list(csv.DictReader(source))
            self.assertEqual(len(rows), 3)
            self.assertEqual(
                [int(row["timestamp_ns"]) for row in rows],
                [2_000_000_000, 2_050_000_000, 2_100_000_000],
            )

    async def test_mediapipe_inference_does_not_run_on_the_asyncio_thread(self):
        bus = EventBus()
        results = bus.subscribe("plugin.result.mediapipe_gesture", capacity=1)
        recognizer = FakeRecognizer()
        plugin = MediaPipeGesturePlugin(recognizer_factory=lambda _settings: recognizer)
        event_loop_thread_id = threading.get_ident()
        await plugin.start(PluginContext("mediapipe_gesture", bus))

        bus.publish(
            "camera.frames",
            CameraFrame(1, 10, 20, np.zeros((2, 2, 3), dtype=np.uint8)),
        )
        await asyncio.wait_for(results.get(), timeout=1)

        self.assertNotEqual(recognizer.process_thread_id, event_loop_thread_id)
        await plugin.stop()

    async def test_mediapipe_initialization_does_not_run_on_the_asyncio_thread(self):
        factory_threads = []

        def factory(_settings):
            factory_threads.append(threading.get_ident())
            return FakeRecognizer()

        plugin = MediaPipeGesturePlugin(recognizer_factory=factory)
        event_loop_thread_id = threading.get_ident()

        await plugin.start(PluginContext("mediapipe_gesture", EventBus()))

        self.assertNotEqual(factory_threads[0], event_loop_thread_id)
        await plugin.stop()

    async def test_mediapipe_stop_waits_for_active_worker_before_closing(self):
        bus = EventBus()
        recognizer = SlowRecognizer()
        plugin = MediaPipeGesturePlugin(recognizer_factory=lambda _settings: recognizer)
        await plugin.start(PluginContext("mediapipe_gesture", bus))
        bus.publish(
            "camera.frames",
            CameraFrame(1, 10, 20, np.zeros((2, 2, 3), dtype=np.uint8)),
        )
        started = await asyncio.to_thread(recognizer.started.wait, 1)
        self.assertTrue(started)

        await plugin.stop()

        self.assertFalse(recognizer.closed_before_finished)

    def test_mediapipe_preserves_legacy_hand_metadata_and_palm_center(self):
        landmarks = [
            SimpleNamespace(x=index / 20, y=(20 - index) / 20, z=index / 100)
            for index in range(21)
        ]
        result = SimpleNamespace(
            hand_landmarks=[landmarks],
            gestures=[[SimpleNamespace(category_name="Open_Palm", score=0.91)]],
            handedness=[[SimpleNamespace(category_name="Right", score=0.88)]],
        )

        observation = observation_from_result(result, timestamp_ms=123)

        self.assertTrue(observation.hand_detected)
        self.assertEqual(observation.gesture, "OPEN")
        self.assertEqual(observation.handedness, "Right")
        self.assertAlmostEqual(observation.handedness_score, 0.88)
        self.assertAlmostEqual(observation.hand_x, (0 + 5 + 9 + 13 + 17) / 5 / 20)
        self.assertAlmostEqual(
            observation.hand_y,
            sum((20 - index) / 20 for index in (0, 5, 9, 13, 17)) / 5,
        )

    def test_mediapipe_preserves_all_detected_hands_for_overlay(self):
        first = [SimpleNamespace(x=0.1, y=0.2, z=0.3) for _ in range(21)]
        second = [SimpleNamespace(x=0.7, y=0.8, z=0.9) for _ in range(21)]
        result = SimpleNamespace(
            hand_landmarks=[first, second],
            gestures=[
                [SimpleNamespace(category_name="Open_Palm", score=0.91)],
                [SimpleNamespace(category_name="Closed_Fist", score=0.89)],
            ],
            handedness=[
                [SimpleNamespace(category_name="Left", score=0.88)],
                [SimpleNamespace(category_name="Right", score=0.86)],
            ],
        )

        observation = observation_from_result(result, timestamp_ms=123)
        payload = observation.as_payload()

        self.assertEqual(len(observation.hands), 2)
        self.assertEqual([hand.gesture for hand in observation.hands], ["OPEN", "FIST"])
        self.assertEqual(payload["hands"][1]["handedness"], "Right")

    def test_body_state_uses_legacy_sitting_standing_angle_threshold(self):
        classify = getattr(body_recognizer, "body_state_from_knee_angle", None)
        self.assertIsNotNone(classify)

        self.assertEqual(classify(134.9), "SITTING")
        self.assertEqual(classify(135.0), "STANDING")

    def test_body_state_preserves_complete_normalized_and_world_landmarks(self):
        def result_with_leg(hip, knee, ankle):
            normalized = [
                SimpleNamespace(
                    x=index / 100,
                    y=index / 200,
                    z=-index / 300,
                    visibility=0.8,
                    presence=0.9,
                )
                for index in range(33)
            ]
            world = [
                SimpleNamespace(
                    x=index / 10,
                    y=index / 20,
                    z=-index / 30,
                    visibility=0.7,
                    presence=0.6,
                )
                for index in range(33)
            ]
            for indices in ((23, 25, 27), (24, 26, 28)):
                for index, coordinates in zip(indices, (hip, knee, ankle)):
                    world[index] = SimpleNamespace(
                        x=coordinates[0],
                        y=coordinates[1],
                        z=coordinates[2],
                        visibility=0.7,
                        presence=0.6,
                    )
            return SimpleNamespace(
                pose_landmarks=[normalized],
                pose_world_landmarks=[world],
            )

        standing = body_observation_from_result(
            result_with_leg((0, 1, 0), (0, 0, 0), (0, -1, 0)),
            timestamp_ms=10,
        )
        sitting = body_observation_from_result(
            result_with_leg((0, 1, 0), (1, 1, 0), (1, 0, 0)),
            timestamp_ms=20,
        )

        self.assertEqual(standing.state, "STANDING")
        self.assertAlmostEqual(standing.knee_angle, 180.0)
        self.assertEqual(sitting.state, "SITTING")
        self.assertAlmostEqual(sitting.knee_angle, 90.0)
        self.assertTrue(hasattr(sitting, "pose_landmarks"))
        self.assertTrue(hasattr(sitting, "pose_world_landmarks"))
        self.assertEqual(len(sitting.pose_landmarks), 33 * 5)
        self.assertEqual(len(sitting.pose_world_landmarks), 33 * 5)
        self.assertEqual(sitting.pose_landmarks[:5], (0.0, 0.0, 0.0, 0.8, 0.9))
        self.assertEqual(sitting.pose_world_landmarks[:5], (0.0, 0.0, 0.0, 0.7, 0.6))

    def test_body_state_is_unknown_without_a_detected_pose(self):
        observation = body_observation_from_result(
            SimpleNamespace(pose_landmarks=[], pose_world_landmarks=[]),
            timestamp_ms=30,
        )

        self.assertEqual(observation.state, "UNKNOWN")
        self.assertFalse(observation.pose_detected)
        self.assertIsNone(observation.knee_angle)

    async def test_body_state_records_only_raw_pose_data(self):
        bus = EventBus()
        results = bus.subscribe("plugin.result.mediapipe_body_state", capacity=1)
        plugin = MediaPipeBodyStatePlugin(
            recognizer_factory=lambda _settings: FakeBodyRecognizer()
        )
        await plugin.start(PluginContext("mediapipe_body_state", bus))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(
                directory=Path(directory),
                recording_started_perf_ns=1,
                recording_stopped_perf_ns=None,
            )
            await plugin.on_session_start(session)
            bus.publish(
                "camera.frames",
                CameraFrame(9, 10, 20_000_000, np.zeros((2, 2, 3), dtype=np.uint8)),
            )
            result = await asyncio.wait_for(results.get(), timeout=1)
            await plugin.on_session_stop(session)

            self.assertEqual(result["state"], "SITTING")
            self.assertEqual(result["timestamp_ns"], 20_000_000)
            output = (
                Path(directory)
                / "plugins/mediapipe_body_state/predictions.csv"
            )
            with output.open(newline="") as source:
                rows = list(csv.DictReader(source))
            landmark_components = ["x", "y", "z", "visibility", "presence"]
            self.assertEqual(
                list(rows[0]),
                [
                    "frame_id",
                    "timestamp_ns",
                ]
                + [
                    f"pose_{index}_{component}"
                    for index in range(33)
                    for component in landmark_components
                ]
                + [
                    f"world_{index}_{component}"
                    for index in range(33)
                    for component in landmark_components
                ],
            )
            self.assertEqual(rows[0]["timestamp_ns"], "20000000")
            self.assertEqual(rows[0]["pose_0_x"], "0.0")
            self.assertEqual(rows[0]["pose_0_presence"], "4.0")
            self.assertEqual(rows[0]["pose_32_presence"], "164.0")
            self.assertEqual(rows[0]["world_0_x"], "1000.0")
            self.assertEqual(rows[0]["world_32_presence"], "1164.0")
            self.assertNotIn("pose_landmarks_json", rows[0])
            self.assertNotIn("pose_world_landmarks_json", rows[0])
            self.assertNotIn("t_prepare", rows[0])
            self.assertNotIn("t_seat_off", rows[0])
            self.assertNotIn("t_standing", rows[0])
            self.assertNotIn("state", rows[0])
            self.assertNotIn("knee_angle", rows[0])
        await plugin.stop()

    async def test_body_state_initialization_does_not_run_on_the_asyncio_thread(self):
        factory_threads = []

        def factory(_settings):
            factory_threads.append(threading.get_ident())
            return FakeBodyRecognizer()

        plugin = MediaPipeBodyStatePlugin(recognizer_factory=factory)
        event_loop_thread_id = threading.get_ident()

        await plugin.start(PluginContext("mediapipe_body_state", EventBus()))

        self.assertNotEqual(factory_threads[0], event_loop_thread_id)
        await plugin.stop()

    async def test_body_state_records_sit_to_stand_count_in_summary_json(self):
        bus = EventBus()
        plugin = MediaPipeBodyStatePlugin(
            recognizer_factory=lambda _settings: FakeBodyRecognizer()
        )
        await plugin.start(PluginContext("mediapipe_body_state", bus))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(
                directory=Path(directory),
                recording_started_perf_ns=1,
                recording_stopped_perf_ns=None,
            )
            await plugin.on_session_start(session)
            states = (
                "STANDING",
                "SITTING",
                "STANDING",
                "STANDING",
                "SITTING",
                "STANDING",
            )
            for frame_id, state in enumerate(states, start=1):
                plugin._emit_observation(
                    CameraFrame(
                        frame_id,
                        frame_id,
                        frame_id * 1_000,
                        np.zeros((2, 2, 3), dtype=np.uint8),
                    ),
                    BodyStateObservation(
                        frame_id=frame_id,
                        timestamp_ns=0,
                        state=state,
                    ),
                )
            await plugin.on_session_stop(session)

            summary = json.loads(
                (
                    Path(directory)
                    / "plugins/mediapipe_body_state/summary.json"
                ).read_text(encoding="utf-8")
            )
            self.assertEqual(summary, {"sit_to_stand_count": 2})
        await plugin.stop()

    async def test_body_state_stop_waits_for_active_worker_before_closing(self):
        bus = EventBus()
        recognizer = SlowBodyRecognizer()
        plugin = MediaPipeBodyStatePlugin(
            recognizer_factory=lambda _settings: recognizer
        )
        await plugin.start(PluginContext("mediapipe_body_state", bus))
        bus.publish(
            "camera.frames",
            CameraFrame(1, 10, 20, np.zeros((2, 2, 3), dtype=np.uint8)),
        )
        started = await asyncio.to_thread(recognizer.started.wait, 1)
        self.assertTrue(started)

        await plugin.stop()

        self.assertFalse(recognizer.closed_before_finished)

    async def test_body_state_session_stop_drains_only_frames_captured_in_recording_window(self):
        bus = EventBus()
        recognizer = SlowBodyRecognizer()
        plugin = MediaPipeBodyStatePlugin(
            recognizer_factory=lambda _settings: recognizer
        )
        await plugin.start(PluginContext("mediapipe_body_state", bus))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(
                directory=Path(directory),
                recording_started_perf_ns=100,
                recording_stopped_perf_ns=None,
            )
            await plugin.on_session_start(session)
            bus.publish(
                "camera.frames",
                CameraFrame(1, 150, 1_500, np.zeros((2, 2, 3), dtype=np.uint8)),
            )
            started = await asyncio.to_thread(recognizer.started.wait, 1)
            self.assertTrue(started)
            bus.publish(
                "camera.frames",
                CameraFrame(2, 175, 1_750, np.zeros((2, 2, 3), dtype=np.uint8)),
            )
            session.recording_stopped_perf_ns = 200

            await plugin.on_session_stop(session)

            output = (
                Path(directory)
                / "plugins/mediapipe_body_state/predictions.csv"
            )
            with output.open(newline="") as source:
                rows = list(csv.DictReader(source))
            self.assertEqual([row["frame_id"] for row in rows], ["1", "2"])
        await plugin.stop()

    async def test_emg_model_resets_warmup_after_counter_gap_and_records_prediction(self):
        bus = EventBus()
        results = bus.subscribe("plugin.result.emg_hand_state", capacity=2)
        plugin = EmgHandStatePlugin(model=FakeModel())
        await plugin.start(PluginContext("emg_hand_state", bus))
        with tempfile.TemporaryDirectory() as directory:
            session = SimpleNamespace(directory=Path(directory))
            await plugin.on_session_start(session)
            plugin.process_batch(
                IndexedExgBatch(0, exg_batch(1, 200, 1_000), 1_000_000_000)
            )
            plugin.process_batch(
                IndexedExgBatch(200, exg_batch(50, 249, 2_000), 2_000_000_000)
            )
            with self.assertRaises(asyncio.QueueEmpty):
                results.get_nowait()
            plugin.process_batch(
                IndexedExgBatch(449, exg_batch(49, 1, 2_249), 3_000_000_000)
            )
            result = await results.get()
            await plugin.on_session_stop(session)

            self.assertEqual(result["state"], "stone")
            self.assertEqual(result["sensor_tick"], 2_249)
            self.assertEqual(result["timestamp_ns"], 3_000_000_000)
            output = Path(directory) / "plugins/emg_hand_state/predictions.csv"
            self.assertIn("stone", output.read_text())
        await plugin.stop()


if __name__ == "__main__":
    unittest.main()
