import tempfile
import unittest
import asyncio
import json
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


def write_plugin(
    root: Path,
    plugin_id: str,
    *,
    dependencies=(),
    source=PLUGIN_SOURCE,
    frontend_module: str | None = None,
) -> Path:
    directory = root / plugin_id
    directory.mkdir()
    dependencies_yaml = "[" + ", ".join(dependencies) + "]"
    frontend_yaml = (
        f"frontend_module: {json.dumps(frontend_module)}\n"
        if frontend_module is not None
        else ""
    )
    (directory / "manifest.yaml").write_text(
        f'''id: {plugin_id}
name: {plugin_id.title()}
version: 1.0.0
dependencies: {dependencies_yaml}
consumes: []
produces: []
supports_recording: false
settings_schema: {{}}
{frontend_yaml}''',
        encoding="utf-8",
    )
    (directory / "plugin.py").write_text(source, encoding="utf-8")
    return directory


class PluginManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_frontend_path_resolves_declared_file_and_serializes_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin_directory = write_plugin(
                root,
                "visual",
                frontend_module="frontend.js",
            )
            frontend = plugin_directory / "frontend.js"
            frontend.write_text("export const ready = true;\n", encoding="utf-8")
            manager = PluginManager(root, EventBus())
            manager.discover()

            self.assertEqual(manager.frontend_path("visual"), frontend.resolve())
            self.assertEqual(
                manager.status("visual").as_dict()["frontend_module"],
                "frontend.js",
            )

    async def test_frontend_path_returns_none_when_manifest_has_no_frontend(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_plugin(root, "headless")
            manager = PluginManager(root, EventBus())
            manager.discover()

            self.assertIsNone(manager.frontend_path("headless"))

    async def test_empty_frontend_module_is_rejected_during_discovery(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_plugin(root, "empty", frontend_module="")
            manager = PluginManager(root, EventBus())

            with self.assertRaisesRegex(ValueError, "frontend_module"):
                manager.discover()

    async def test_frontend_path_rejects_absolute_parent_and_symlink_escapes(self):
        cases = ("absolute", "parent", "symlink")
        for case in cases:
            with self.subTest(case=case), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                outside = root / "outside.js"
                outside.write_text("export {};\n", encoding="utf-8")
                declared = {
                    "absolute": str(outside),
                    "parent": "../outside.js",
                    "symlink": "frontend.js",
                }[case]
                plugin_directory = write_plugin(
                    root,
                    case,
                    frontend_module=declared,
                )
                if case == "symlink":
                    (plugin_directory / "frontend.js").symlink_to(outside)
                manager = PluginManager(root, EventBus())
                manager.discover()

                with self.assertRaises(ValueError):
                    manager.frontend_path(case)

    async def test_frontend_path_rejects_missing_declared_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_plugin(root, "missing", frontend_module="frontend.js")
            manager = PluginManager(root, EventBus())
            manager.discover()

            with self.assertRaises(FileNotFoundError):
                manager.frontend_path("missing")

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

    async def test_dynamic_plugin_supports_dataclasses_with_postponed_annotations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = '''from __future__ import annotations
from dataclasses import dataclass

@dataclass(frozen=True)
class Frame:
    value: int

class ExamplePlugin:
    async def start(self, context):
        self.frame = Frame(1)
    async def stop(self): pass
    async def on_session_start(self, session): pass
    async def on_session_stop(self, session): pass

def create_plugin(): return ExamplePlugin()
'''
            write_plugin(root, "dataclass_plugin", source=source)
            manager = PluginManager(root, EventBus())
            manager.discover()

            await manager.enable("dataclass_plugin")

            self.assertEqual(manager.status("dataclass_plugin").state, "running")

    async def test_dynamic_plugin_can_import_sibling_modules(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            plugin_directory = write_plugin(
                root,
                "with_helper",
                source='''from .helper import STARTED_VALUE

class ExamplePlugin:
    async def start(self, context): self.value = STARTED_VALUE
    async def stop(self): pass
    async def on_session_start(self, session): pass
    async def on_session_stop(self, session): pass

def create_plugin(): return ExamplePlugin()
''',
            )
            (plugin_directory / "helper.py").write_text(
                "STARTED_VALUE = 42\n",
                encoding="utf-8",
            )
            manager = PluginManager(root, EventBus())
            manager.discover()

            await manager.enable("with_helper")

            self.assertEqual(manager.status("with_helper").state, "running")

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

    async def test_concurrent_enable_requests_start_plugin_only_once(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            marker = root / "starts.txt"
            source = f'''import asyncio
from pathlib import Path
class ExamplePlugin:
    async def start(self, context):
        await asyncio.sleep(0.01)
        with Path({str(marker)!r}).open("a", encoding="utf-8") as output:
            output.write("started\\n")
    async def stop(self): pass
    async def on_session_start(self, session): pass
    async def on_session_stop(self, session): pass
def create_plugin(): return ExamplePlugin()
'''
            write_plugin(root, "slow", source=source)
            manager = PluginManager(root, EventBus())
            manager.discover()

            await asyncio.gather(
                manager.enable("slow"),
                manager.enable("slow"),
            )

            self.assertEqual(marker.read_text(encoding="utf-8"), "started\n")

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

    async def test_reenable_after_runtime_error_stops_failed_instance_first(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stopped = root / "stopped.txt"
            source = f'''import asyncio
from pathlib import Path
class ExamplePlugin:
    async def start(self, context):
        self.context = context
        self.task = asyncio.create_task(self.fail())
    async def fail(self):
        await asyncio.sleep(0)
        self.context.report_error(RuntimeError("worker failed"))
    async def stop(self):
        Path({str(stopped)!r}).write_text("stopped", encoding="utf-8")
        await self.task
    async def on_session_start(self, session): pass
    async def on_session_stop(self, session): pass
def create_plugin(): return ExamplePlugin()
'''
            write_plugin(root, "detector", source=source)
            manager = PluginManager(root, EventBus())
            manager.discover()
            await manager.enable("detector")
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertEqual(manager.status("detector").state, "error")

            await manager.enable("detector")

            self.assertTrue(stopped.exists())


if __name__ == "__main__":
    unittest.main()
