import tempfile
import unittest
import asyncio
from pathlib import Path

from emg_receiver.plugins.manager import (
    DependencyInUseError,
    PluginManager,
    PluginStartError,
)
from emg_receiver.runtime.event_bus import EventBus


PLUGIN_SOURCE = '''
class ExamplePlugin:
    def __init__(self):
        self.started = False

    async def start(self, context):
        self.started = True

    async def stop(self):
        self.started = False

    async def on_session_start(self, session):
        pass

    async def on_session_stop(self, session):
        pass

def create_plugin():
    return ExamplePlugin()
'''


def write_plugin(root: Path, plugin_id: str, *, dependencies=(), source=PLUGIN_SOURCE) -> Path:
    directory = root / plugin_id
    directory.mkdir()
    dependencies_yaml = "[" + ", ".join(dependencies) + "]"
    (directory / "manifest.yaml").write_text(
        f'''id: {plugin_id}
name: {plugin_id.title()}
version: 1.0.0
dependencies: {dependencies_yaml}
consumes: []
produces: []
supports_recording: false
settings_schema: {{}}
''',
        encoding="utf-8",
    )
    (directory / "plugin.py").write_text(source, encoding="utf-8")
    return directory


class PluginManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_discovery_does_not_import_plugin_until_enable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "imported.txt"
            source = f'''from pathlib import Path
Path({str(marker)!r}).write_text("yes", encoding="utf-8")
{PLUGIN_SOURCE}
'''
            write_plugin(root, "lazy", source=source)
            manager = PluginManager(root, EventBus())

            manager.discover()
            self.assertFalse(marker.exists())
            self.assertEqual(manager.status("lazy").state, "disabled")

            await manager.enable("lazy")
            self.assertTrue(marker.exists())
            self.assertEqual(manager.status("lazy").state, "running")

    async def test_dependency_is_started_and_cannot_stop_while_in_use(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_plugin(root, "camera")
            write_plugin(root, "gesture", dependencies=("camera",))
            manager = PluginManager(root, EventBus())
            manager.discover()

            await manager.enable("gesture")

            self.assertEqual(manager.status("camera").state, "running")
            with self.assertRaisesRegex(DependencyInUseError, "gesture"):
                await manager.disable("camera")
            await manager.disable("gesture")
            await manager.disable("camera")
            self.assertEqual(manager.status("camera").state, "disabled")

    async def test_failed_plugin_is_isolated_from_running_plugin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_plugin(root, "healthy")
            write_plugin(
                root,
                "broken",
                source=PLUGIN_SOURCE.replace(
                    "self.started = True",
                    'raise RuntimeError("model cannot load")',
                ),
            )
            manager = PluginManager(root, EventBus())
            manager.discover()
            await manager.enable("healthy")

            with self.assertRaisesRegex(PluginStartError, "model cannot load"):
                await manager.enable("broken")

            self.assertEqual(manager.status("broken").state, "error")
            self.assertEqual(manager.status("healthy").state, "running")

    async def test_mutation_lock_rejects_enable_and_disable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_plugin(root, "camera")
            manager = PluginManager(root, EventBus())
            manager.discover()
            manager.set_mutations_locked(True)

            with self.assertRaisesRegex(RuntimeError, "recording"):
                await manager.enable("camera")

    async def test_runtime_plugin_error_updates_status_and_reports_warning(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = '''import asyncio
class ExamplePlugin:
    async def start(self, context):
        self.task = asyncio.create_task(self.fail(context))
    async def fail(self, context):
        await asyncio.sleep(0)
        context.report_error(RuntimeError("inference crashed"))
    async def stop(self):
        await self.task
    async def on_session_start(self, session): pass
    async def on_session_stop(self, session): pass
def create_plugin(): return ExamplePlugin()
'''
            write_plugin(root, "detector", source=source)
            warnings = []
            manager = PluginManager(
                root,
                EventBus(),
                on_error=lambda plugin_id, message: warnings.append((plugin_id, message)),
            )
            manager.discover()

            await manager.enable("detector")
            await asyncio.sleep(0)
            await asyncio.sleep(0)

            self.assertEqual(manager.status("detector").state, "error")
            self.assertIn("inference crashed", manager.status("detector").error)
            self.assertEqual(warnings, [("detector", "inference crashed")])


if __name__ == "__main__":
    unittest.main()
