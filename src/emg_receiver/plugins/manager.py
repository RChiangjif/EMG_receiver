from __future__ import annotations

import asyncio
from dataclasses import replace
import importlib.util
from pathlib import Path
import sys
from types import ModuleType
from typing import Any, Callable

import yaml

from emg_receiver.runtime.event_bus import EventBus
from .base import Plugin, PluginContext, PluginManifest, PluginStatus


class PluginError(RuntimeError):
    pass


class PluginStartError(PluginError):
    pass


class DependencyInUseError(PluginError):
    pass


class PluginManager:
    def __init__(
        self,
        plugin_root: str | Path,
        bus: EventBus,
        settings: dict[str, dict[str, Any]] | None = None,
        on_error: Callable[[str, str], None] | None = None,
    ) -> None:
        self.plugin_root = Path(plugin_root)
        self.bus = bus
        self.settings = settings or {}
        self.on_error = on_error
        self._statuses: dict[str, PluginStatus] = {}
        self._instances: dict[str, Plugin] = {}
        self._modules: dict[str, ModuleType] = {}
        self._mutations_locked = False
        self._mutation_lock = asyncio.Lock()

    def discover(self) -> tuple[PluginManifest, ...]:
        discovered: dict[str, PluginStatus] = {}
        if not self.plugin_root.exists():
            self._statuses = {}
            return ()
        for manifest_path in sorted(self.plugin_root.glob("*/manifest.yaml")):
            with manifest_path.open(encoding="utf-8") as source:
                values = yaml.safe_load(source)
            if not isinstance(values, dict):
                raise ValueError(f"{manifest_path} must contain a YAML mapping")
            manifest = PluginManifest.from_mapping(values, manifest_path.parent)
            if manifest.id in discovered:
                raise ValueError(f"duplicate plugin id {manifest.id!r}")
            if not (manifest_path.parent / "plugin.py").is_file():
                raise ValueError(f"plugin {manifest.id!r} has no plugin.py")
            discovered[manifest.id] = PluginStatus(manifest)
        for status in discovered.values():
            missing = [item for item in status.manifest.dependencies if item not in discovered]
            if missing:
                raise ValueError(
                    f"plugin {status.manifest.id!r} has missing dependencies: {', '.join(missing)}"
                )
        self._statuses = discovered
        return tuple(status.manifest for status in discovered.values())

    def set_mutations_locked(self, locked: bool) -> None:
        self._mutations_locked = bool(locked)

    def status(self, plugin_id: str) -> PluginStatus:
        try:
            return self._statuses[plugin_id]
        except KeyError as error:
            raise KeyError(f"unknown plugin {plugin_id!r}") from error

    def statuses(self) -> tuple[PluginStatus, ...]:
        return tuple(self._statuses.values())

    def frontend_path(self, plugin_id: str) -> Path | None:
        manifest = self.status(plugin_id).manifest
        if manifest.frontend_module is None:
            return None
        if manifest.directory is None:
            raise ValueError(f"plugin {plugin_id!r} has no source directory")
        declared = Path(manifest.frontend_module)
        if declared.is_absolute():
            raise ValueError(f"plugin {plugin_id!r} frontend path is unsafe")
        directory = manifest.directory.resolve()
        path = (directory / declared).resolve()
        if not path.is_relative_to(directory):
            raise ValueError(f"plugin {plugin_id!r} frontend path is unsafe")
        if not path.is_file():
            raise FileNotFoundError(f"plugin {plugin_id!r} frontend file is missing")
        return path

    async def enable(self, plugin_id: str) -> None:
        self._require_mutable()
        async with self._mutation_lock:
            self._require_mutable()
            await self._enable(plugin_id, stack=())

    async def _enable(self, plugin_id: str, stack: tuple[str, ...]) -> None:
        status = self.status(plugin_id)
        if status.state == "running":
            return
        if status.state == "error" and plugin_id in self._instances:
            failed_instance = self._instances[plugin_id]
            try:
                await failed_instance.stop()
            except Exception as error:
                self._set_state(plugin_id, "error", str(error))
                raise PluginStartError(
                    f"plugin {plugin_id!r} cleanup failed: {error}"
                ) from error
            self._instances.pop(plugin_id, None)
            self._modules.pop(plugin_id, None)
        if plugin_id in stack:
            raise PluginStartError(f"plugin dependency cycle: {' -> '.join(stack + (plugin_id,))}")
        for dependency in status.manifest.dependencies:
            await self._enable(dependency, stack + (plugin_id,))
        self._set_state(plugin_id, "loading")
        try:
            module = self._load_module(status.manifest)
            factory = getattr(module, "create_plugin", None)
            if not callable(factory):
                raise TypeError("plugin.py must define create_plugin()")
            instance = factory()
            context = PluginContext(
                plugin_id,
                self.bus,
                self.settings.get(plugin_id),
                error_handler=lambda error: self._runtime_error(plugin_id, error),
            )
            await instance.start(context)
        except Exception as error:
            self._set_state(plugin_id, "error", str(error))
            raise PluginStartError(f"plugin {plugin_id!r} failed: {error}") from error
        self._instances[plugin_id] = instance
        self._modules[plugin_id] = module
        self._set_state(plugin_id, "running")

    async def disable(self, plugin_id: str) -> None:
        self._require_mutable()
        async with self._mutation_lock:
            self._require_mutable()
            await self._disable(plugin_id)

    async def _disable(self, plugin_id: str) -> None:
        status = self.status(plugin_id)
        if status.state == "disabled":
            return
        dependents = sorted(
            item.manifest.id
            for item in self._statuses.values()
            if item.state == "running" and plugin_id in item.manifest.dependencies
        )
        if dependents:
            raise DependencyInUseError(
                f"plugin {plugin_id!r} is required by {', '.join(dependents)}"
            )
        instance = self._instances.get(plugin_id)
        self._set_state(plugin_id, "stopping")
        try:
            if instance is not None:
                await instance.stop()
        except Exception as error:
            self._set_state(plugin_id, "error", str(error))
            raise PluginError(f"plugin {plugin_id!r} failed to stop: {error}") from error
        self._instances.pop(plugin_id, None)
        self._modules.pop(plugin_id, None)
        self._set_state(plugin_id, "disabled")

    def running_recording_plugins(self) -> tuple[tuple[PluginManifest, Plugin], ...]:
        return tuple(
            (self._statuses[plugin_id].manifest, instance)
            for plugin_id, instance in self._instances.items()
            if self._statuses[plugin_id].manifest.supports_recording
            and self._statuses[plugin_id].state == "running"
        )

    def _load_module(self, manifest: PluginManifest) -> ModuleType:
        assert manifest.directory is not None
        path = manifest.directory / "plugin.py"
        package_name = f"emg_receiver_dynamic_plugin_{manifest.id.replace('-', '_')}"
        module_name = f"{package_name}.plugin"
        spec = importlib.util.spec_from_file_location(module_name, path)
        if spec is None or spec.loader is None:
            raise ImportError(f"cannot load {path}")
        previous_modules = {
            name: module
            for name, module in sys.modules.items()
            if name == package_name or name.startswith(f"{package_name}.")
        }
        for name in previous_modules:
            sys.modules.pop(name, None)
        package = ModuleType(package_name)
        package.__package__ = package_name
        package.__path__ = [str(manifest.directory)]
        sys.modules[package_name] = package
        module = importlib.util.module_from_spec(spec)
        sys.modules[module_name] = module
        try:
            spec.loader.exec_module(module)
        except Exception:
            for name in tuple(sys.modules):
                if name == package_name or name.startswith(f"{package_name}."):
                    sys.modules.pop(name, None)
            sys.modules.update(previous_modules)
            raise
        return module

    def _set_state(self, plugin_id: str, state: str, error: str | None = None) -> None:
        self._statuses[plugin_id] = replace(
            self._statuses[plugin_id], state=state, error=error
        )

    def _runtime_error(self, plugin_id: str, error: Exception) -> None:
        message = str(error) or error.__class__.__name__
        self._set_state(plugin_id, "error", message)
        self.bus.publish(
            "plugin.error",
            {"plugin_id": plugin_id, "message": message},
        )
        if self.on_error is not None:
            self.on_error(plugin_id, message)

    def _require_mutable(self) -> None:
        if self._mutations_locked:
            raise RuntimeError("plugin changes are locked while recording")
