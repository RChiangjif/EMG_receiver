import unittest
import warnings
from html.parser import HTMLParser
from pathlib import Path
import re

import yaml

warnings.filterwarnings(
    "ignore",
    message="Using `httpx` with `starlette.testclient` is deprecated.*",
)

from fastapi.testclient import TestClient

from emg_receiver.app import RuntimeServices, create_app
from emg_receiver.runtime.event_bus import EventBus

from tests.web.test_api import FakePlugins, FakeReceiver, FakeSessions, FakeWaveform


class IdCollector(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids = set()
        self.attributes = {}

    def handle_starttag(self, _tag, attrs):
        values = dict(attrs)
        if "id" in values:
            self.ids.add(values["id"])
            self.attributes[values["id"]] = values


class StaticUiTests(unittest.TestCase):
    def test_hip_angle_module_serves_chart_and_releases_shared_pose_and_camera_on_shutdown(self):
        import tempfile
        from types import SimpleNamespace

        from emg_receiver.plugins.manager import PluginManager

        stopped = []

        class FakeDependency:
            def __init__(self, plugin_id):
                self.plugin_id = plugin_id

            async def start(self, _context):
                pass

            async def stop(self):
                stopped.append(self.plugin_id)

        root = Path(__file__).resolve().parents[2] / "src/emg_receiver/plugins/builtin"
        bus = EventBus()
        manager = PluginManager(root, bus)
        manager.discover()
        load_module = manager._load_module
        manager._load_module = lambda manifest: (
            load_module(manifest) if manifest.id == "mediapipe_hip_angle"
            else SimpleNamespace(create_plugin=lambda: FakeDependency(manifest.id))
        )
        with tempfile.TemporaryDirectory() as directory:
            services = RuntimeServices(
                bus=bus, receiver=FakeReceiver(), waveform=FakeWaveform(), plugins=manager,
                sessions=FakeSessions(directory), settings={}, auto_plugins=(),
            )
            with TestClient(create_app(services)) as client:
                response = client.put("/api/v1/plugins/mediapipe_hip_angle/state", json={"enabled": True})
                self.assertEqual(response.status_code, 200)
                for plugin_id in ("camera", "mediapipe_body_state", "mediapipe_hip_angle"):
                    self.assertEqual(manager.status(plugin_id).state, "running")
                self.assertEqual(client.get("/api/v1/plugins/mediapipe_hip_angle/frontend.js").status_code, 200)
                self.assertEqual(client.get("/static/hip_angle_chart.js?v=20261019-4").status_code, 200)
                parser = IdCollector()
                parser.feed(client.get("/").text)
                self.assertIn("data-review-only", parser.attributes["hip-angle-module"])
                self.assertEqual(parser.attributes["hip-angle-toggle"]["aria-pressed"], "true")
            for plugin_id in ("camera", "mediapipe_body_state", "mediapipe_hip_angle"):
                self.assertEqual(manager.status(plugin_id).state, "disabled")
        self.assertEqual(stopped, ["mediapipe_body_state", "camera"])
        self.assertFalse(bus.has_subscribers("plugin.result.mediapipe_body_state"))

    def test_review_camera_has_skeleton_only_default_and_video_visibility_module(self):
        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(encoding="utf-8")
        css = (root / "src/emg_receiver/web/static/style.css").read_text(encoding="utf-8")

        self.assertIn('id="review-video"', html)
        self.assertIn('id="camera-overlay"', html)
        self.assertIn('id="review-camera-module"', html)
        self.assertIn('id="review-camera-toggle"', html)
        self.assertRegex(css, r"body\.review-mode\s+#review-video\s*\{[^}]*opacity:\s*0\s*;")
        self.assertRegex(css, r"body\.review-mode\.review-camera-video-visible\s+#review-video\s*\{[^}]*opacity:\s*1\s*;")
        self.assertRegex(css, r"#camera-overlay\s*\{[^}]*position:\s*absolute\s*;")

    def test_live_and_review_tabs_share_dashboard_without_navigation(self):
        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(encoding="utf-8")
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(encoding="utf-8")

        parser = IdCollector()
        parser.feed(html)
        self.assertTrue({
            "live-tab", "review-tab", "review-controls", "review-session",
            "review-play", "review-back", "review-forward", "review-progress",
            "review-video", "review-models", "review-timelines",
            "camera-label-module", "camera-label-toggle",
        } <= parser.ids)
        self.assertEqual(parser.attributes["live-tab"]["aria-selected"], "true")
        self.assertEqual(parser.attributes["review-tab"]["aria-selected"], "false")
        self.assertIn("disabled", parser.attributes["review-play"])
        self.assertIn("new ReviewController", javascript)
        self.assertIn("await reviewController.loadModels()", javascript)
        self.assertIn("event.key === 'ArrowRight'", javascript)
        self.assertIn("event.key === 'ArrowLeft'", javascript)
        self.assertNotIn("location.href", javascript)

    def test_review_reuses_four_waveforms_and_one_camera_overlay_without_acc(self):
        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(encoding="utf-8")
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(encoding="utf-8")

        self.assertEqual(html.count('id="camera-overlay"'), 1)
        self.assertEqual(html.count('data-waveform-channel='), 4)
        self.assertIn('class="channel-chart acc-chart" data-live-only', html)
        self.assertIn("cameraOverlay.setRecordedPose", javascript)
        self.assertIn("135° BODY STATE", javascript)
        self.assertIn("modelTimelineGeometry", javascript)

    def test_initial_camera_markup_does_not_claim_a_reconnection(self):
        html = (
            Path(__file__).resolve().parents[2]
            / "src/emg_receiver/web/static/index.html"
        ).read_text(encoding="utf-8")

        self.assertNotIn(">CONNECTING<", html)

    def test_waveform_uses_binary_socket_and_sixty_fps_renderer(self):
        root = Path(__file__).resolve().parents[2]
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )
        html = (root / "src/emg_receiver/web/static/index.html").read_text(
            encoding="utf-8"
        )

        self.assertIn("from '/static/waveform_stream.js?v=20261006-5'", javascript)
        self.assertIn("from '/static/waveform_renderer.js?v=20261019-4'", javascript)
        self.assertIn("/api/v1/waveform", javascript)
        self.assertIn('binaryType = \'arraybuffer\'', javascript)
        self.assertIn("new WaveformStreamStore", javascript)
        self.assertIn("decodeWaveformFrame", javascript)
        self.assertNotIn("waveform.snapshot", javascript)
        self.assertIn('src="/static/app.js?v=20261019-11"', html)

    def test_background_poll_does_not_fetch_or_redraw_waveform_state(self):
        source = (
            Path(__file__).resolve().parents[2]
            / "src/emg_receiver/web/static/app.js"
        ).read_text(encoding="utf-8")

        polling = source[source.index("window.setInterval(async () => {"):]
        self.assertIn("renderPolledPlugins(await api('/plugins'));", polling)
        self.assertNotIn("render(await api('/state'));", polling)

    def test_recording_is_not_blocked_by_optional_clock_sync(self):
        source = (
            Path(__file__).resolve().parents[2]
            / "src/emg_receiver/web/static/app.js"
        ).read_text(encoding="utf-8")
        self.assertIn(
            "ui.record.disabled = !next.waveform.ready || !next.receiver.protocol_ready;",
            source,
        )
        self.assertNotIn(
            "ui.record.disabled = !next.waveform.ready || !next.receiver.clock_ready;",
            source,
        )

    def test_detector_frontends_follow_the_plugin_visualization_contract(self):
        root = Path(__file__).resolve().parents[2]
        builtins = root / "src/emg_receiver/plugins/builtin"
        manifests = {
            plugin_id: yaml.safe_load(
                (builtins / plugin_id / "manifest.yaml").read_text(encoding="utf-8")
            )
            for plugin_id in ("camera", "emg_hand_state", "mediapipe_gesture")
        }
        self.assertNotIn("frontend_module", manifests["camera"])
        self.assertEqual(
            manifests["emg_hand_state"]["frontend_module"],
            "frontend.js",
        )
        self.assertEqual(
            manifests["mediapipe_gesture"]["frontend_module"],
            "frontend.js",
        )

        hand_state = (builtins / "emg_hand_state/frontend.js").read_text(
            encoding="utf-8"
        )
        gesture = (builtins / "mediapipe_gesture/frontend.js").read_text(
            encoding="utf-8"
        )
        for source in (hand_state, gesture):
            self.assertIn("from '/static/plugin_chart.js?v=20261019-3'", source)
            self.assertIn("export function createVisualization", source)
            self.assertIn("onEvent", source)
            self.assertIn("destroy", source)
            self.assertIn("event.timestamp_ns", source)
            self.assertIn("payload.confidence", source)

        self.assertIn("plugin.result.emg_hand_state", hand_state)
        self.assertIn("payload.state", hand_state)
        self.assertIn("PAPER: '#4D96FF'", hand_state)
        self.assertIn("STONE: '#FF9F43'", hand_state)
        self.assertIn("UNKNOWN: '#6B7280'", hand_state)
        self.assertIn("plugin.result.mediapipe_gesture", gesture)
        self.assertIn("payload.hand_detected", gesture)
        self.assertIn("payload.gesture", gesture)
        self.assertIn("'UNKNOWN'", gesture)

    def test_dashboard_exposes_instrument_regions_without_decorative_effects(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            services = RuntimeServices(
                bus=EventBus(),
                receiver=FakeReceiver(),
                waveform=FakeWaveform(),
                plugins=FakePlugins(),
                sessions=FakeSessions(directory),
                settings={},
            )
            client = TestClient(create_app(services))
            html = client.get("/").text
            css = client.get("/static/style.css").text.lower()

        parser = IdCollector()
        parser.feed(html)
        self.assertTrue(
            {"status-bar", "waveform-grid", "plugins", "camera-panel"}
            <= parser.ids
        )
        self.assertIn("color-scheme: dark", css)
        self.assertNotIn("gradient(", css)
        self.assertNotIn("backdrop-filter", css)
        self.assertNotIn("@keyframes", css)

    def test_dashboard_keeps_camera_visible_and_has_no_manual_connection_or_events(self):
        import tempfile

        with tempfile.TemporaryDirectory() as directory:
            services = RuntimeServices(
                bus=EventBus(),
                receiver=FakeReceiver(),
                waveform=FakeWaveform(),
                plugins=FakePlugins(),
                sessions=FakeSessions(directory),
                settings={},
            )
            client = TestClient(create_app(services))
            html = client.get("/").text
            css = client.get("/static/style.css").text.lower()

        parser = IdCollector()
        parser.feed(html)
        self.assertNotIn("connect-button", parser.ids)
        self.assertIn("reconnect-button", parser.ids)
        self.assertNotIn("events", parser.ids)
        self.assertIn("camera-state", parser.ids)
        self.assertIn("camera-overlay", parser.ids)
        self.assertNotIn("hidden", parser.attributes["camera-panel"])
        self.assertNotIn("min-width: 960px", css)
        self.assertIn("@media (max-width: 640px)", css)

    def test_reconnect_button_is_immediately_left_of_start(self):
        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(
            encoding="utf-8"
        )
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )

        self.assertLess(html.index('id="reconnect-button"'), html.index('id="record-button"'))
        self.assertIn("api('/ble/reconnect'", javascript)
        self.assertIn("ui.ble.textContent = 'RECONNECTING'", javascript)
        self.assertIn("ui.ble.textContent = 'RECONNECT FAILED'", javascript)
        self.assertIn("event.type === 'receiver.status'", javascript)
        self.assertIn('src="/static/app.js?v=20261019-11"', html)

    def test_waveform_draws_all_channels_in_five_second_window_with_marker_styles(self):
        root = Path(__file__).resolve().parents[2]
        renderer = (
            root / "src/emg_receiver/web/static/waveform_renderer.js"
        ).read_text(encoding="utf-8")
        stream = (root / "src/emg_receiver/web/static/waveform_stream.js").read_text(
            encoding="utf-8"
        )

        self.assertIn("CHANNEL_NAMES", renderer)
        self.assertIn("this.waveformCanvases.forEach", renderer)
        self.assertIn("setLineDash(marker.kind === 'stop'", renderer)
        self.assertIn("TIME (S)", renderer)
        self.assertIn("WAITING FOR ACC PACKETS", renderer)
        self.assertIn("capacities.exg", stream)
        self.assertIn("capacities.acc", stream)

    def test_connection_and_exg_stream_have_separate_statuses(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(
            encoding="utf-8"
        )
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )

        self.assertIn('id="data-state"', html)
        self.assertIn("receiver.protocol_ready ? 'STREAMING' : 'WAIT'", javascript)
        self.assertIn("WAITING FOR TS01 EXG DATA", javascript)
        self.assertIn("receiver.last_error", javascript)
        self.assertIn("SIGNAL SATURATED", javascript)

    def test_waveform_has_four_live_channel_toggles(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(
            encoding="utf-8"
        )
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )
        css = (root / "src/emg_receiver/web/static/style.css").read_text(
            encoding="utf-8"
        )

        for channel in range(1, 5):
            self.assertIn(f'id="channel-toggle-{channel}"', html)
            self.assertIn(f'id="waveform-{channel}"', html)
        self.assertEqual(html.count('class="waveform-canvas"'), 5)
        self.assertEqual(html.count('data-channel-index="'), 4)
        self.assertIn("data-waveform-channel", html)
        self.assertIn("querySelectorAll('[data-waveform-channel]')", javascript)
        self.assertIn("channels: selectedChannels", javascript)
        self.assertIn("next.session.state !== 'idle'", javascript)
        self.assertIn("new WaveformRenderer", javascript)
        self.assertIn("waveformStore.configure(control)", javascript)
        self.assertIn(
            "grid-template-columns: minmax(0, 1fr) minmax(0, 1fr)",
            css,
        )
        self.assertNotIn("grid-template-columns: minmax(0, 2fr)", css)

    def test_modules_panel_shares_display_filter_control_between_live_and_review(self):
        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(
            encoding="utf-8"
        )
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )

        modules = html.index("<h2>MODULES</h2>")
        filter_form = html.index('id="waveform-filter-form"')
        plugins = html.index('id="plugins"')
        self.assertLess(modules, filter_form)
        self.assertLess(filter_form, plugins)
        self.assertIn('id="waveform-filter-low"', html)
        self.assertIn('id="waveform-filter-high"', html)
        self.assertIn("waveform_filter: { low_hz: lowHz, high_hz: highHz }", javascript)
        self.assertIn("RAW RECORDING AND MODEL INPUT ARE UNAFFECTED", html)
        parser = IdCollector()
        parser.feed(html)
        self.assertNotIn("data-live-only", parser.attributes["waveform-filter-form"])
        self.assertIn("await reviewController.refreshWaveform()", javascript)
        self.assertIn('src="/static/app.js?v=20261019-11"', html)

    def test_camera_overlay_draws_multiple_hands_and_reports_both_fps_values(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )
        overlay = (root / "src/emg_receiver/web/static/camera_overlay.js").read_text(
            encoding="utf-8"
        )
        css = (root / "src/emg_receiver/web/static/style.css").read_text(
            encoding="utf-8"
        )

        self.assertIn("handObservation?.hands", overlay)
        self.assertIn("mediapipe.status", javascript)
        self.assertIn("? `MP ${inferenceFps.toFixed(1)} FPS`", javascript)
        self.assertIn(": 'MP WAIT'", javascript)
        self.assertIn("classList.toggle('warning'", javascript)
        self.assertIn(".metric.warning", css)

    def test_modules_name_the_hand_mediapipe_control_unambiguously(self):
        root = Path(__file__).resolve().parents[2]
        manifest = yaml.safe_load(
            (
                root
                / "src/emg_receiver/plugins/builtin/mediapipe_gesture/manifest.yaml"
            ).read_text(encoding="utf-8")
        )
        javascript = (
            root / "src/emg_receiver/web/static/app.js"
        ).read_text(encoding="utf-8")

        self.assertEqual(manifest["name"], "Hand Gesture (MediaPipe)")
        self.assertIn("plugin.id !== 'camera'", javascript)
        self.assertIn("const enabled = plugin.state !== 'running'", javascript)
        self.assertIn("await setPlugin(plugin.id, enabled)", javascript)
        self.assertIn("enabled ? 'LOADING…' : 'STOPPING…'", javascript)
        self.assertIn("loading: 'LOADING…'", javascript)

    def test_camera_overlay_receives_body_state_events(self):
        root = Path(__file__).resolve().parents[2]
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )
        html = (root / "src/emg_receiver/web/static/index.html").read_text(
            encoding="utf-8"
        )

        self.assertIn(
            "from '/static/camera_overlay.js?v=20261019-1'",
            javascript,
        )
        self.assertIn("cameraOverlay.onEvent(event);", javascript)
        self.assertIn('aria-label="MediaPipe landmark overlay"', html)
        self.assertIn('src="/static/app.js?v=20261019-11"', html)

    def test_plugin_visualization_host_is_below_waveforms_and_wired_to_events(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        html = (root / "src/emg_receiver/web/static/index.html").read_text(
            encoding="utf-8"
        )
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )
        css = (root / "src/emg_receiver/web/static/style.css").read_text(
            encoding="utf-8"
        )

        fourth_waveform = html.index('id="waveform-4"')
        visualizations = html.index('id="plugin-visualizations"')
        warmup = html.index('id="warmup"')
        self.assertLess(fourth_waveform, visualizations)
        self.assertLess(visualizations, warmup)
        self.assertIn("import { PluginVisualizationHost }", javascript)
        self.assertIn("new PluginVisualizationHost", javascript)
        self.assertIn("pluginVisualizations.reconcile(next.plugins)", javascript)
        dispatch = javascript.index("pluginVisualizations.dispatch(event)")
        camera_handling = javascript.index("event.type === 'camera.status'")
        self.assertLess(dispatch, camera_handling)
        self.assertIn("grid-template-columns: minmax(0, 1fr) minmax(0, 1fr)", css)
        self.assertIn(".plugin-visualization", css)
        self.assertIn("max-width: 100%", css)

    def test_plugin_chart_styles_keep_canvas_bounded_without_decorative_motion(self):
        from pathlib import Path

        css = (
            Path(__file__).resolve().parents[2]
            / "src/emg_receiver/web/static/style.css"
        ).read_text(encoding="utf-8").lower()

        self.assertIn(".plugin-chart-summary", css)
        self.assertIn(".plugin-chart-current", css)
        self.assertIn(".plugin-chart-confidence", css)
        self.assertIn(".plugin-chart-legend", css)
        self.assertIn(".plugin-chart-canvas", css)
        self.assertIn("width: 100%", css)
        self.assertNotIn("gradient(", css)
        self.assertNotIn("@keyframes", css)


if __name__ == "__main__":
    unittest.main()
