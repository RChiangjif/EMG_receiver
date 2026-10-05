import unittest
import warnings
from html.parser import HTMLParser
from pathlib import Path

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
            self.assertIn("from '/static/plugin_chart.js'", source)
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
        self.assertIn('src="/static/app.js?v=20261005-4"', html)

    def test_waveform_draws_all_channels_in_five_second_window_with_marker_styles(self):
        from pathlib import Path

        javascript = (
            Path(__file__).resolve().parents[2]
            / "src/emg_receiver/web/static/app.js"
        ).read_text(encoding="utf-8")

        self.assertNotIn("waveform.channels.CH1", javascript)
        self.assertIn("CHANNEL_NAMES.map", javascript)
        self.assertIn("VISIBLE_WAVEFORM_SECONDS = 5", javascript)
        self.assertIn("VISIBLE_WAVEFORM_POINTS = 1250", javascript)
        self.assertIn("setLineDash(marker.kind === 'stop'", javascript)
        self.assertIn("TIME (S)", javascript)
        self.assertIn("channelName", javascript)
        self.assertIn("drawAcceleration(waveform.acceleration)", javascript)
        self.assertIn("WAITING FOR ACC PACKETS", javascript)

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
        self.assertIn("allValues.length === times.length", javascript)
        self.assertIn(
            "grid-template-columns: minmax(0, 1fr) minmax(0, 1fr)",
            css,
        )
        self.assertNotIn("grid-template-columns: minmax(0, 2fr)", css)

    def test_camera_overlay_draws_multiple_hands_and_reports_both_fps_values(self):
        from pathlib import Path

        root = Path(__file__).resolve().parents[2]
        javascript = (root / "src/emg_receiver/web/static/app.js").read_text(
            encoding="utf-8"
        )
        css = (root / "src/emg_receiver/web/static/style.css").read_text(
            encoding="utf-8"
        )

        self.assertIn("observation?.hands", javascript)
        self.assertIn("mediapipe.status", javascript)
        self.assertIn("MP ${mediapipeStatus.inference_fps.toFixed(1)} FPS", javascript)
        self.assertIn("classList.toggle('warning'", javascript)
        self.assertIn(".metric.warning", css)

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
