import unittest
import warnings
from html.parser import HTMLParser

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
        self.assertTrue({"status-bar", "waveform", "plugins", "camera-panel"} <= parser.ids)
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
        self.assertNotIn("events", parser.ids)
        self.assertIn("camera-state", parser.ids)
        self.assertNotIn("hidden", parser.attributes["camera-panel"])
        self.assertNotIn("min-width: 960px", css)
        self.assertIn("@media (max-width: 900px)", css)


if __name__ == "__main__":
    unittest.main()
