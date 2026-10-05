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
from emg_receiver.plugins.manager import PluginManager
from emg_receiver.recording.session import AcquisitionReadiness, SessionManager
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
        self.interruptions = []
        self.reconnects = 0

    def readiness(self):
        return AcquisitionReadiness(True, True, True)

    async def scan(self):
        return [DeviceInfo(id="uuid", name="EXG_34DA4082", rssi=-42)]

    async def connect(self, target=None):
        self.connected_target = target

    async def disconnect(self):
        self.connected_target = None

    async def reconnect(self):
        self.reconnects += 1

    async def start_recording_sync(self):
        self.recording_sync = True

    async def stop_recording_sync(self):
        self.recording_sync = False

    async def interrupt_recording(self, reason):
        self.interruptions.append(reason)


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
        self.channel_indices = None

    def set_channel_indices(self, channel_indices):
        self.channel_indices = tuple(channel_indices)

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
        self.channel_indices = (0,)

    def set_channel_indices(self, channel_indices):
        self.channel_indices = tuple(channel_indices)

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


def write_web_plugin(
    root: Path,
    plugin_id: str,
    *,
    frontend_module: str | None = None,
) -> Path:
    directory = root / plugin_id
    directory.mkdir()
    frontend_line = (
        f"frontend_module: {frontend_module}\n"
        if frontend_module is not None
        else ""
    )
    (directory / "manifest.yaml").write_text(
        f"""id: {plugin_id}
name: {plugin_id.title()}
version: 1.0.0
dependencies: []
consumes: []
produces: []
supports_recording: false
settings_schema: {{}}
{frontend_line}""",
        encoding="utf-8",
    )
    (directory / "plugin.py").write_text(
        "def create_plugin():\n    raise RuntimeError('not loaded by route')\n",
        encoding="utf-8",
    )
    return directory


def frontend_test_client(plugin_root: Path) -> TestClient:
    plugins = PluginManager(plugin_root, EventBus())
    plugins.discover()
    services = RuntimeServices(
        bus=plugins.bus,
        receiver=FakeReceiver(),
        waveform=FakeWaveform(),
        plugins=plugins,
        sessions=FakeSessions(plugin_root / "sessions"),
        settings={},
        auto_plugins=(),
    )
    return TestClient(create_app(services))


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

        response = self.client.post("/api/v1/ble/reconnect")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.receiver.reconnects, 1)

    def test_reconnect_is_rejected_while_recording(self):
        self.sessions.state = "recording"

        response = self.client.post("/api/v1/ble/reconnect")

        self.assertEqual(response.status_code, 409)
        self.assertEqual(self.receiver.reconnects, 0)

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

    def test_final_sync_failure_still_finalizes_recording_with_existing_fit(self):
        async def failed_final_sync():
            raise OSError("BLE disconnected during final sync")

        self.receiver.stop_recording_sync = failed_final_sync
        started = self.client.post("/api/v1/sessions", json={})

        stopped = self.client.post(
            f"/api/v1/sessions/{started.json()['id']}/stop",
            json={},
        )

        self.assertEqual(stopped.status_code, 200)
        self.assertEqual(stopped.json()["state"], "completed")
        self.assertEqual(self.sessions.state, "idle")
        self.assertFalse(self.plugins.locked)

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

    def test_channel_settings_apply_live_to_waveform_and_recording(self):
        response = self.client.patch("/api/v1/settings", json={"channels": [1, 3]})

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.services.settings["channels"], [1, 3])
        self.assertEqual(self.services.waveform.channel_indices, (1, 3))
        self.assertEqual(self.sessions.channel_indices, (1, 3))

        disabled = self.client.patch("/api/v1/settings", json={"channels": []})
        self.assertEqual(disabled.status_code, 200)
        self.assertEqual(self.services.waveform.channel_indices, ())
        self.assertEqual(self.sessions.channel_indices, ())

    def test_preview_requires_running_camera(self):
        response = self.client.get("/api/v1/camera/stream.mjpeg")
        self.assertEqual(response.status_code, 409)


class PluginFrontendApiTests(unittest.TestCase):
    def test_frontend_route_serves_only_the_declared_javascript(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin_directory = write_web_plugin(
                root,
                "visual",
                frontend_module="frontend.js",
            )
            source = "export function createVisualization() {}\n"
            (plugin_directory / "frontend.js").write_text(source, encoding="utf-8")
            with frontend_test_client(root) as client:
                response = client.get("/api/v1/plugins/visual/frontend.js")

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.text, source)
            self.assertTrue(
                response.headers["content-type"].startswith("text/javascript")
            )
            self.assertEqual(response.headers["cache-control"], "no-store")

    def test_frontend_route_hides_unknown_missing_and_unsafe_targets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_web_plugin(root, "headless")
            write_web_plugin(root, "missing", frontend_module="frontend.js")
            outside = root / "outside.js"
            outside.write_text("secret frontend\n", encoding="utf-8")
            write_web_plugin(root, "unsafe", frontend_module="../outside.js")
            with frontend_test_client(root) as client:
                responses = [
                    client.get("/api/v1/plugins/unknown/frontend.js"),
                    client.get("/api/v1/plugins/headless/frontend.js"),
                    client.get("/api/v1/plugins/missing/frontend.js"),
                    client.get("/api/v1/plugins/unsafe/frontend.js"),
                ]

            for response in responses:
                self.assertEqual(response.status_code, 404)
                self.assertNotIn(str(outside), response.text)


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


class ShutdownTests(unittest.TestCase):
    def test_shutdown_interrupts_active_session_before_plugins_are_disabled(self):
        events = []

        class OrderedReceiver(FakeReceiver):
            async def interrupt_recording(self, reason):
                events.append(("interrupt", reason))

        class OrderedPlugins(FakePlugins):
            async def disable(self, plugin_id):
                events.append(("disable", plugin_id))
                await super().disable(plugin_id)

        with tempfile.TemporaryDirectory() as directory:
            receiver = OrderedReceiver()
            plugins = OrderedPlugins()
            plugins.states["camera"] = "running"
            services = RuntimeServices(
                bus=EventBus(),
                receiver=receiver,
                waveform=FakeWaveform(),
                plugins=plugins,
                sessions=FakeSessions(directory),
                settings={},
                auto_plugins=(),
            )
            with TestClient(create_app(services)) as client:
                started = client.post("/api/v1/sessions", json={})
                self.assertEqual(started.status_code, 201)

        self.assertEqual(events[0], ("interrupt", "Application shutdown"))
        self.assertEqual(events[1], ("disable", "camera"))

    def test_shutdown_finalizes_real_session_files_without_tmp_leftovers(self):
        import json

        with tempfile.TemporaryDirectory() as directory:
            sessions = SessionManager(directory)

            class FinalizingReceiver(FakeReceiver):
                async def interrupt_recording(self, reason):
                    await sessions.interrupt(
                        reason,
                        clock_fit=self.time_sync.fit(),
                        epoch_anchor=self.epoch_anchor,
                        observations=self.time_sync.observations,
                    )

            services = RuntimeServices(
                bus=EventBus(),
                receiver=FinalizingReceiver(),
                waveform=FakeWaveform(),
                plugins=FakePlugins(),
                sessions=sessions,
                settings={},
                auto_plugins=(),
            )
            with TestClient(create_app(services)) as client:
                response = client.post("/api/v1/sessions", json={})
                self.assertEqual(response.status_code, 201)
                session_id = response.json()["id"]

            session_dir = Path(directory) / session_id
            manifest = json.loads((session_dir / "session.json").read_text())
            self.assertEqual(manifest["state"], "interrupted")
            self.assertEqual(manifest["failure_reason"], "Application shutdown")
            self.assertTrue((session_dir / "exg/samples.csv").exists())
            self.assertEqual(list(session_dir.rglob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
