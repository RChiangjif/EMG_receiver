import tempfile
import unittest
import warnings
import asyncio
from pathlib import Path
from types import SimpleNamespace

import numpy as np

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated.*",
)

from fastapi.testclient import TestClient

from emg_receiver.app import RuntimeServices, _supervise_plugin, create_app
from emg_receiver.config import ConfigStore
from emg_receiver.core.models import ExgBatch
from emg_receiver.core.time_sync import ClockFit
from emg_receiver.recording.session import AcquisitionReadiness
from emg_receiver.runtime.event_bus import EventBus
from emg_receiver.services.connection import DeviceInfo


class FakeReceiver:
    def __init__(self):
        self.status = SimpleNamespace(as_dict=lambda: {
            "state": "connected",
            "protocol_ready": True,
            "clock_ready": True,
        })
        self.epoch_anchor = (1_000_000_000, 5_000_000)
        self.time_sync = SimpleNamespace(
            observations=[],
            fit=lambda: ClockFit(10_000, 1_000, 5_000_000, 8),
        )
        self.connected_target = None

    def readiness(self):
        return AcquisitionReadiness(True, True, True)

    async def scan(self):
        return [DeviceInfo(id="uuid", name="EXG_34DA4082", rssi=-42)]

    async def connect(self, target=None):
        self.connected_target = target

    async def disconnect(self):
        self.connected_target = None

    async def start_recording_sync(self):
        self.recording_sync = True

    async def stop_recording_sync(self):
        self.recording_sync = False


class FakePlugins:
    def __init__(self):
        self.locked = False
        self.states = {"camera": "disabled", "detector": "disabled"}

    def statuses(self):
        return tuple(
            SimpleNamespace(
                state=state,
                as_dict=lambda plugin_id=plugin_id, state=state: {
                    "id": plugin_id,
                    "state": state,
                    "name": plugin_id,
                    "dependencies": [],
                },
                manifest=SimpleNamespace(id=plugin_id),
            )
            for plugin_id, state in self.states.items()
        )

    def status(self, plugin_id):
        return next(item for item in self.statuses() if item.manifest.id == plugin_id)

    async def enable(self, plugin_id):
        self.states[plugin_id] = "running"

    async def disable(self, plugin_id):
        self.states[plugin_id] = "disabled"

    def set_mutations_locked(self, locked):
        self.locked = locked

    def running_recording_plugins(self):
        return ()


class FakeSessions:
    def __init__(self, root):
        self.sessions_root = Path(root)
        self.state = "idle"
        self.active = None

    async def start(self, _readiness, **_kwargs):
        self.state = "recording"
        self.active = SimpleNamespace(
            session_id="20261004_120000_1",
            directory=self.sessions_root / "20261004_120000_1",
        )
        return self.active

    async def stop(self, **_kwargs):
        completed = self.active
        self.state = "idle"
        self.active = None
        return completed


class FakeWaveform:
    ready = True

    def __init__(self):
        self.markers = []

    def add_marker(self, kind):
        self.markers.append(kind)

    def snapshot(self, max_points=1000):
        return {
            "ready": True,
            "received_samples": 2500,
            "time_s": [-0.004, 0.0],
            "channels": {"CH1": [0.0, 0.1]},
            "markers": [],
        }


class ApiTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.bus = EventBus()
        self.receiver = FakeReceiver()
        self.plugins = FakePlugins()
        self.sessions = FakeSessions(self.temp.name)
        services = RuntimeServices(
            bus=self.bus,
            receiver=self.receiver,
            waveform=FakeWaveform(),
            plugins=self.plugins,
            sessions=self.sessions,
            settings={"device_name": "EXG_34DA4082", "channels": [0]},
            settings_store=ConfigStore(Path(self.temp.name) / "settings.yaml"),
        )
        self.services = services
        self.client = TestClient(create_app(services))

    def tearDown(self):
        self.client.close()
        self.temp.cleanup()

    def test_state_and_ble_control_use_versioned_routes(self):
        state = self.client.get("/api/v1/state").json()
        self.assertEqual(state["receiver"]["state"], "connected")
        devices = self.client.get("/api/v1/ble/devices").json()
        self.assertEqual(devices[0]["id"], "uuid")

        response = self.client.post("/api/v1/ble/connect", json={"target": "uuid"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.receiver.connected_target, "uuid")

    def test_recording_locks_plugins_until_stop(self):
        started = self.client.post("/api/v1/sessions", json={})
        self.assertEqual(started.status_code, 201)
        self.assertTrue(self.plugins.locked)

        rejected = self.client.put(
            "/api/v1/plugins/camera/state",
            json={"enabled": True},
        )
        self.assertEqual(rejected.status_code, 409)

        stopped = self.client.post(
            "/api/v1/sessions/20261004_120000_1/stop",
            json={},
        )
        self.assertEqual(stopped.status_code, 200)
        self.assertFalse(self.plugins.locked)
        self.assertEqual(self.services.waveform.markers, ["start", "stop"])

    def test_foreign_host_and_origin_cannot_control_hardware(self):
        foreign_host = self.client.post(
            "/api/v1/ble/disconnect",
            headers={"host": "attacker.example"},
        )
        self.assertEqual(foreign_host.status_code, 403)
        foreign_origin = self.client.post(
            "/api/v1/ble/disconnect",
            headers={"origin": "https://attacker.example"},
        )
        self.assertEqual(foreign_origin.status_code, 403)

    def test_websocket_sends_enveloped_snapshot_and_bus_event(self):
        with self.client.websocket_connect(
            "/api/v1/events",
            headers={"origin": "http://testserver"},
        ) as websocket:
            snapshot = websocket.receive_json()
            self.assertEqual(snapshot["type"], "state.snapshot")
            self.assertEqual(snapshot["source"], "server")
            self.assertIsInstance(snapshot["timestamp_ns"], int)

            self.bus.publish("plugin.result.detector", {"state": "FIST"})
            event = websocket.receive_json()
            self.assertEqual(event["type"], "plugin.result.detector")
            self.assertEqual(event["payload"]["state"], "FIST")

    def test_websocket_ignores_binary_internal_streams(self):
        with self.client.websocket_connect(
            "/api/v1/events",
            headers={"origin": "http://testserver"},
        ) as websocket:
            websocket.receive_json()
            self.bus.publish(
                "exg.samples",
                ExgBatch(
                    sensor_ticks=np.array([1], dtype=np.uint64),
                    counters=np.array([1], dtype=np.uint8),
                    channels=np.zeros((4, 1)),
                    received_perf_ns=1,
                ),
            )
            self.bus.publish("camera.preview", b"jpeg")
            self.bus.publish("plugin.result.detector", {"state": "OPEN"})

            event = websocket.receive_json()

            self.assertEqual(event["type"], "plugin.result.detector")

    def test_invalid_settings_are_rejected_without_mutating_live_state(self):
        response = self.client.patch("/api/v1/settings", json={"channels": [0, 0]})

        self.assertEqual(response.status_code, 422)
        self.assertEqual(self.services.settings["channels"], [0])
        self.assertFalse((Path(self.temp.name) / "settings.yaml").exists())

    def test_preview_requires_running_camera(self):
        response = self.client.get("/api/v1/camera/stream.mjpeg")
        self.assertEqual(response.status_code, 409)


class PluginSupervisorTests(unittest.IsolatedAsyncioTestCase):
    async def test_supervisor_cleans_up_failed_camera_and_retries_until_running(self):
        class RetryPlugins:
            def __init__(self):
                self.state = "disabled"
                self.actions = []
                self.running = asyncio.Event()

            def status(self, _plugin_id):
                return SimpleNamespace(state=self.state)

            async def enable(self, plugin_id):
                self.actions.append(("enable", plugin_id))
                if self.actions.count(("enable", plugin_id)) == 1:
                    self.state = "error"
                    raise RuntimeError("camera not present")
                self.state = "running"
                self.running.set()

            async def disable(self, plugin_id):
                self.actions.append(("disable", plugin_id))
                self.state = "disabled"

        plugins = RetryPlugins()
        task = asyncio.create_task(_supervise_plugin(plugins, "camera", retry_delay=0))
        try:
            await asyncio.wait_for(plugins.running.wait(), timeout=1)
        finally:
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task

        self.assertEqual(
            plugins.actions,
            [("enable", "camera"), ("disable", "camera"), ("enable", "camera")],
        )


if __name__ == "__main__":
    unittest.main()
