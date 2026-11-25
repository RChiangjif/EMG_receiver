from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from emg_receiver.runtime.event_bus import EventBus, LossPolicy, Subscription


@dataclass(frozen=True)
class PluginManifest:
    id: str
    name: str
    version: str
    dependencies: tuple[str, ...] = ()
    consumes: tuple[str, ...] = ()
    produces: tuple[str, ...] = ()
    supports_recording: bool = False
    settings_schema: dict[str, Any] = field(default_factory=dict)
    frontend_module: str | None = None
    directory: Path | None = field(default=None, compare=False)

    @classmethod
    def from_mapping(cls, values: dict[str, Any], directory: Path) -> "PluginManifest":
        required = ("id", "name", "version")
        for name in required:
            if not isinstance(values.get(name), str) or not values[name].strip():
                raise ValueError(f"plugin manifest {name} must be a non-empty string")
        plugin_id = values["id"].strip()
        if plugin_id != directory.name:
            raise ValueError("plugin id must match its directory name")
        list_fields: dict[str, tuple[str, ...]] = {}
        for name in ("dependencies", "consumes", "produces"):
            raw = values.get(name, [])
            if not isinstance(raw, list) or any(not isinstance(item, str) for item in raw):
                raise ValueError(f"plugin manifest {name} must be a string list")
            list_fields[name] = tuple(raw)
        supports_recording = values.get("supports_recording", False)
        if type(supports_recording) is not bool:
            raise ValueError("plugin manifest supports_recording must be boolean")
        settings_schema = values.get("settings_schema", {})
        if not isinstance(settings_schema, dict):
            raise ValueError("plugin manifest settings_schema must be a mapping")
        frontend_module = values.get("frontend_module")
        if frontend_module is not None:
            if not isinstance(frontend_module, str) or not frontend_module.strip():
                raise ValueError(
                    "plugin manifest frontend_module must be a non-empty string"
                )
            frontend_module = frontend_module.strip()
        return cls(
            id=plugin_id,
            name=values["name"].strip(),
            version=values["version"].strip(),
            supports_recording=supports_recording,
            settings_schema=settings_schema,
            frontend_module=frontend_module,
            directory=directory,
            **list_fields,
        )


@dataclass(frozen=True)
class PluginStatus:
    manifest: PluginManifest
    state: str = "disabled"
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "id": self.manifest.id,
            "name": self.manifest.name,
            "version": self.manifest.version,
            "dependencies": list(self.manifest.dependencies),
            "consumes": list(self.manifest.consumes),
            "produces": list(self.manifest.produces),
            "supports_recording": self.manifest.supports_recording,
            "settings_schema": self.manifest.settings_schema,
            "frontend_module": self.manifest.frontend_module,
            "state": self.state,
            "error": self.error,
        }


class PluginContext:
    def __init__(
        self,
        plugin_id: str,
        bus: EventBus,
        settings: dict[str, Any] | None = None,
        error_handler: Callable[[Exception], None] | None = None,
    ) -> None:
        self.plugin_id = plugin_id
        self.bus = bus
        self.settings = settings or {}
        self._error_handler = error_handler

    def subscribe(
        self,
        stream: str,
        *,
        capacity: int | None = 1,
        loss_policy: LossPolicy = LossPolicy.DROP_OLDEST,
    ) -> Subscription:
        return self.bus.subscribe(stream, capacity, loss_policy)

    def publish(self, stream: str, value: Any) -> None:
        self.bus.publish(stream, value)

    def report_error(self, error: Exception) -> None:
        if self._error_handler is not None:
            self._error_handler(error)


class Plugin(Protocol):
    async def start(self, context: PluginContext) -> None: ...
    async def stop(self) -> None: ...
    async def on_session_start(self, session: Any) -> None: ...
    async def on_session_stop(self, session: Any) -> None: ...
