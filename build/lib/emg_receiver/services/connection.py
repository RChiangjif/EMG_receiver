from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from emg_receiver.core.protocol import TX_UUID


@dataclass(frozen=True)
class DeviceInfo:
    id: str
    name: str
    rssi: int | None


class ConnectionService:
    """Own the single Bleak client and retain scanned native device objects."""

    def __init__(
        self,
        *,
        scanner=None,
        client_factory=None,
        scan_timeout: float = 8.0,
    ) -> None:
        if scanner is None or client_factory is None:
            from bleak import BleakClient, BleakScanner

            scanner = scanner or BleakScanner
            client_factory = client_factory or BleakClient
        self.scanner = scanner
        self.client_factory = client_factory
        self.scan_timeout = scan_timeout
        self.client = None
        self.device = None
        self._devices: dict[str, Any] = {}

    async def scan(self) -> list[DeviceInfo]:
        discovered = await self.scanner.discover(
            timeout=self.scan_timeout,
            return_adv=True,
        )
        results: list[DeviceInfo] = []
        self._devices = {}
        items = discovered.values() if isinstance(discovered, dict) else discovered
        for item in items:
            if isinstance(item, tuple):
                device, advertisement = item
                local_name = getattr(advertisement, "local_name", None)
                rssi = getattr(advertisement, "rssi", None)
            else:
                device = item
                local_name = None
                rssi = getattr(device, "rssi", None)
            name = getattr(device, "name", None) or local_name or "Unknown BLE device"
            identifier = str(getattr(device, "address", ""))
            if not identifier:
                continue
            self._devices[identifier] = device
            results.append(DeviceInfo(identifier, name, rssi))
        return results

    async def connect(
        self,
        target: str,
        notification_handler,
        *,
        before_notify: Callable[[Any], Awaitable[None]] | None = None,
    ) -> Any:
        devices = await self.scan()
        selected = next(
            (
                self._devices[item.id]
                for item in devices
                if item.id == target or item.name == target
            ),
            None,
        )
        if selected is None:
            raise LookupError(f"BLE device {target!r} was not found")
        client = self.client_factory(selected)
        await client.connect()
        try:
            if before_notify is not None:
                await before_notify(client)
            await client.start_notify(TX_UUID, notification_handler)
        except Exception:
            await client.disconnect()
            raise
        self.device = selected
        self.client = client
        return client

    async def disconnect(self) -> None:
        client = self.client
        self.client = None
        self.device = None
        if client is None:
            return
        try:
            if getattr(client, "is_connected", False):
                try:
                    await client.stop_notify(TX_UUID)
                except Exception:
                    pass
                await client.disconnect()
        finally:
            self.client = None

    async def run_reconnecting(
        self,
        target: str,
        notification_handler,
        on_connected: Callable[[Any], Awaitable[None]],
        stop_event: asyncio.Event,
        *,
        before_notify: Callable[[Any], Awaitable[None]] | None = None,
        on_disconnected: Callable[[str], Awaitable[None]] | None = None,
        on_retrying: Callable[[], Awaitable[None]] | None = None,
        retry_delay: float = 2.0,
    ) -> None:
        while not stop_event.is_set():
            try:
                client = await self.connect(
                    target,
                    notification_handler,
                    before_notify=before_notify,
                )
                await on_connected(client)
                while getattr(client, "is_connected", False) and not stop_event.is_set():
                    try:
                        await asyncio.wait_for(stop_event.wait(), timeout=0.25)
                    except asyncio.TimeoutError:
                        pass
                if not stop_event.is_set() and on_disconnected is not None:
                    await on_disconnected("BLE disconnected")
            except asyncio.CancelledError:
                raise
            except Exception as error:
                if on_disconnected is not None:
                    await on_disconnected(str(error))
            finally:
                await self.disconnect()
            if not stop_event.is_set():
                if on_retrying is not None:
                    await on_retrying()
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=retry_delay)
                except asyncio.TimeoutError:
                    pass
