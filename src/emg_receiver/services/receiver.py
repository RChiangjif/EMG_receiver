from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass, replace
from datetime import datetime
import time
from typing import Any

import numpy as np

from emg_receiver.constants import DEFAULT_DEVICE_NAME
from emg_receiver.core.models import (
    AccBatch,
    ExgBatch,
    IndexedAccBatch,
    IndexedExgBatch,
)
from emg_receiver.core.protocol import (
    AccDataFrame,
    DataFrame,
    EXG_COUNTER_MODULUS,
    LegacyDataFrame,
    NUSStreamParser,
    RX_UUID,
    SyncResponse,
    build_datetime_command,
    decode_data_frame,
    decode_legacy_acc_frame,
    decode_legacy_exg_frame,
)
from emg_receiver.core.time_sync import (
    AmbiguousTickGap,
    ArrivalFloor,
    ClockFit,
    PacketClockEstimator,
    SampleCounterClock,
    HOST_SAMPLE_COUNTER,
    SyncConfig,
    TickUnwrapper,
    anchor_epoch_ns,
    expand_packet_ticks,
)
from emg_receiver.core.waveform import WaveformService
from emg_receiver.recording.session import SessionOverflow, SessionStateError
from emg_receiver.runtime.event_bus import EventBus
from .connection import ConnectionService
from .time_sync_runtime import TimeSyncRuntime


@dataclass
class ReceiverStatus:
    state: str = "idle"
    device_id: str | None = None
    device_name: str | None = None
    protocol_ready: bool = False
    clock_ready: bool = False
    last_error: str | None = None
    packet_count: int = 0
    sample_count: int = 0
    counter_gaps: int = 0
    sync_attempt_count: int = 0
    sync_success_count: int = 0
    timing_source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class ReceiverService:
    def __init__(
        self,
        *,
        bus: EventBus,
        waveform: WaveformService,
        sync_config: SyncConfig,
        sessions=None,
        connection: ConnectionService | None = None,
        device_name: str = DEFAULT_DEVICE_NAME,
        reconnect_delay: float = 2.0,
        datetime_settle_seconds: float = 1.0,
    ) -> None:
        self.bus = bus
        self.waveform = waveform
        self.sessions = sessions
        self.connection = connection or ConnectionService()
        self.device_name = device_name
        self.reconnect_delay = reconnect_delay
        self.datetime_settle_seconds = datetime_settle_seconds
        self.status = ReceiverStatus()
        self.parser = NUSStreamParser()
        self.tick_unwrapper = TickUnwrapper(sync_config.sensor_tick_hz)
        # Data packets and SY01/SR01 replies are independent streams. Sharing
        # an unwrapper makes BLE delivery order look like a device clock fault.
        self.time_sync = TimeSyncRuntime(sync_config)
        self.packet_clock = PacketClockEstimator(sync_config.sensor_tick_hz)
        self.arrival_floor = ArrivalFloor()
        self.sample_clock = SampleCounterClock(waveform.sample_rate)
        before_ns = time.perf_counter_ns()
        epoch_ns = time.time_ns()
        after_ns = time.perf_counter_ns()
        self.display_epoch_anchor = (
            epoch_ns,
            (before_ns + after_ns) // 2,
        )
        self.epoch_anchor: tuple[int, int] | None = None
        self._last_counter: int | None = None
        self._last_legacy_payload: bytes | None = None
        self._last_tick: int | None = None
        self._last_packet_span: int | None = None
        self._stop_event = asyncio.Event()
        self._runner: asyncio.Task[None] | None = None
        self._recording_sync_task: asyncio.Task[None] | None = None
        self._warmup_sync_task: asyncio.Task[None] | None = None
        self._next_burst_id = 1

    async def start(self) -> None:
        if self._runner is not None and not self._runner.done():
            return
        self._stop_event = asyncio.Event()
        await self.handle_retrying()
        self._runner = asyncio.create_task(
            self.connection.run_reconnecting(
                self.device_name,
                self.handle_notification,
                self._establish_sync,
                self._stop_event,
                before_notify=self._prepare_connection,
                on_disconnected=self.handle_disconnect,
                on_retrying=self.handle_retrying,
                retry_delay=self.reconnect_delay,
            )
        )

    async def stop(self) -> None:
        await self._cancel_warmup_sync()
        await self._cancel_recording_sync()
        await self.interrupt_recording("Receiver stopped")
        self._stop_event.set()
        await self.connection.disconnect()
        if self._runner is not None:
            await self._runner
        self._runner = None
        self.status.state = "stopped"
        self._publish_status()

    async def connect(self, target: str | None = None) -> None:
        self.status.state = "connecting"
        self._publish_status()
        client = await self.connection.connect(
            target or self.device_name,
            self.handle_notification,
            before_notify=self._prepare_connection,
        )
        await self._establish_sync(client)

    async def disconnect(self) -> None:
        await self.connection.disconnect()
        await self.handle_disconnect("Disconnected by user")

    async def reconnect(self) -> None:
        """Restart the current BLE connection without restarting the web app."""
        managed = self._runner is not None and not self._runner.done()
        await self._cancel_warmup_sync()
        await self._cancel_recording_sync()
        self.waveform.reset()
        self.bus.publish("waveform.reset", None)
        self.status = ReceiverStatus(state="reconnecting")
        self._publish_status()
        self.bus.publish("waveform.status", self.waveform.metadata())
        if managed:
            self._stop_event.set()
            await self.connection.disconnect()
            assert self._runner is not None
            await self._runner
            self._runner = None
            await self.start()
            return
        await self.connection.disconnect()
        await self.connect()

    async def scan(self):
        return await self.connection.scan()

    async def start_recording_sync(self) -> None:
        await self._cancel_warmup_sync()
        if self.status.timing_source == HOST_SAMPLE_COUNTER:
            return
        if self._recording_sync_task is not None and not self._recording_sync_task.done():
            return
        if self.connection.client is None:
            return
        self._recording_sync_task = asyncio.create_task(self._background_sync_loop())

    async def stop_recording_sync(self) -> None:
        await self._cancel_recording_sync()
        if self.status.timing_source == HOST_SAMPLE_COUNTER:
            return
        client = self.connection.client
        if client is None:
            return
        burst_id = self._next_burst_id
        self._next_burst_id += 1
        await self.time_sync.run_burst(
            client,
            count=self.time_sync.config.final_exchanges,
            burst_id=burst_id,
        )
        self._update_clock_status()

    async def _background_sync_loop(self) -> None:
        try:
            while self.connection.client is not None:
                await asyncio.sleep(self.time_sync.config.background_interval_s)
                client = self.connection.client
                if client is None:
                    break
                burst_id = self._next_burst_id
                self._next_burst_id += 1
                await self.time_sync.run_burst(
                    client,
                    count=self.time_sync.config.background_exchanges,
                    burst_id=burst_id,
                )
                self._update_clock_status()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.status.last_error = f"Background clock sync: {error}"
            self._publish_status()

    async def _cancel_recording_sync(self) -> None:
        if self._recording_sync_task is None:
            return
        self._recording_sync_task.cancel()
        try:
            await self._recording_sync_task
        except asyncio.CancelledError:
            pass
        self._recording_sync_task = None

    async def _cancel_warmup_sync(self) -> None:
        if self._warmup_sync_task is None:
            return
        self._warmup_sync_task.cancel()
        try:
            await self._warmup_sync_task
        except asyncio.CancelledError:
            pass
        self._warmup_sync_task = None

    async def _prepare_connection(self, client) -> None:
        await self._cancel_warmup_sync()
        self.parser.reset()
        self.tick_unwrapper = TickUnwrapper(self.time_sync.config.sensor_tick_hz)
        self.time_sync.reset()
        self.packet_clock.reset()
        self.arrival_floor.reset()
        self.sample_clock.reset()
        self._last_counter = None
        self._last_legacy_payload = None
        self._last_tick = None
        self._last_packet_span = None
        self.status = ReceiverStatus(state="synchronizing")
        device = self.connection.device
        self.status.device_id = str(getattr(device, "address", "")) or None
        self.status.device_name = getattr(device, "name", None)
        # Preserve exg_program2's legacy start handshake: firmware leaves
        # WAITTING_CONNECT_STAT only after accepting CMD_UPDATE_DATETIME.
        await self._write_datetime(client)
        if self.datetime_settle_seconds:
            await asyncio.sleep(self.datetime_settle_seconds)

    async def _write_datetime(self, client) -> None:
        command = build_datetime_command(datetime.now())
        try:
            await client.write_gatt_char(RX_UUID, command, response=True)
        except Exception:
            await client.write_gatt_char(RX_UUID, command, response=False)

    async def _establish_sync(self, client) -> None:
        before_ns = time.perf_counter_ns()
        epoch_ns = time.time_ns()
        after_ns = time.perf_counter_ns()
        self.epoch_anchor = (epoch_ns, (before_ns + after_ns) // 2)
        self.display_epoch_anchor = self.epoch_anchor
        # BLE/data readiness does not depend on clock exchange availability.
        # The burst runs in the background and upgrades clock_ready when any
        # valid SR01 reply arrives.
        self.status.state = "connected"
        self._publish_status()
        self._warmup_sync_task = asyncio.create_task(self._warmup_sync_loop(client))

    async def _warmup_sync_loop(self, client) -> None:
        try:
            await self.time_sync.run_burst(
                client,
                count=self.time_sync.config.initial_exchanges,
                burst_id=0,
            )
            self._update_clock_status()
            while (
                self.connection.client is client and not self.waveform.ready
                and self.status.timing_source != HOST_SAMPLE_COUNTER
            ):
                await asyncio.sleep(self.time_sync.config.background_interval_s)
                if (
                    self.connection.client is not client
                    or self.waveform.ready
                ):
                    break
                burst_id = self._next_burst_id
                self._next_burst_id += 1
                await self.time_sync.run_burst(
                    client,
                    count=self.time_sync.config.background_exchanges,
                    burst_id=burst_id,
                )
                self._update_clock_status()
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self.status.last_error = f"Warm-up clock sync: {error}"
            self._publish_status()

    def handle_notification(self, _sender, data: bytearray | bytes) -> None:
        received_perf_ns = time.perf_counter_ns()
        for message in self.parser.feed(data, received_perf_ns):
            if isinstance(message, SyncResponse):
                self.time_sync.handle_response(message)
                continue
            if isinstance(message, LegacyDataFrame):
                # Repeated GATT notifications contain the same samples; do not
                # count them again or unwrap their counters as a new cycle.
                if message.payload == self._last_legacy_payload:
                    continue
                self._last_legacy_payload = message.payload
            if isinstance(message, (AccDataFrame, LegacyDataFrame)):
                try:
                    batch = AccBatch(
                        axes=decode_legacy_acc_frame(message.payload),
                        received_perf_ns=message.received_perf_ns,
                    )
                except ValueError as error:
                    self.status.last_error = str(error)
                    self._publish_status()
                    continue
                first_sample_index = self.waveform.append_acc(batch)
                self.bus.publish("acc.samples", batch)
                self.bus.publish(
                    "waveform.acc",
                    IndexedAccBatch(
                        first_sample_index,
                        batch,
                        anchor_epoch_ns(
                            self.display_epoch_anchor[0],
                            self.display_epoch_anchor[1],
                            batch.received_perf_ns
                            - (batch.sample_count - 1)
                            * 1_000_000_000
                            // self.waveform.acc_sample_rate,
                        ),
                    ),
                )
                self.bus.publish("waveform.status", self.waveform.metadata())
                if isinstance(message, AccDataFrame):
                    continue
            if isinstance(message, LegacyDataFrame):
                try:
                    counters, channels = decode_legacy_exg_frame(message.payload)
                    ticks = self.sample_clock.expand(counters, message.received_perf_ns)
                    if self._last_counter is not None and int(counters[0]) != self._last_counter % EXG_COUNTER_MODULUS + 1:
                        self.status.counter_gaps += 1
                    self._last_counter = int(counters[-1])
                    self.status.timing_source = HOST_SAMPLE_COUNTER
                    self.status.clock_ready = False
                    if self._warmup_sync_task is not None:
                        self._warmup_sync_task.cancel()
                    batch = ExgBatch(
                        sensor_ticks=np.asarray(ticks, dtype=np.uint64),
                        counters=counters, channels=channels,
                        received_perf_ns=message.received_perf_ns,
                    )
                except ValueError as error:
                    self.status.last_error = str(error)
                    self._publish_status()
                    continue
                self._publish_exg(batch)
                continue
            if not isinstance(message, DataFrame):
                continue
            try:
                decoded = decode_data_frame(message.payload)
                ticks = expand_packet_ticks(
                    decoded.first_tick,
                    decoded.last_tick,
                    tuple(int(value) for value in decoded.counters),
                    self.tick_unwrapper,
                    message.received_perf_ns,
                    validate_host_time=False,
                )
                if self._last_tick is not None and ticks[0] <= self._last_tick:
                    raise ValueError("out-of-order sensor tick")
                counter_gap = (
                    self._last_counter is not None
                    and int(decoded.counters[0]) != self._last_counter % EXG_COUNTER_MODULUS + 1
                )
                packet_span = ticks[-1] - ticks[0]
                tick_gap = (
                    self._last_tick is not None
                    and self._last_packet_span is not None
                    and ticks[0] - self._last_tick
                    > 1.5 * max(packet_span, self._last_packet_span) / 12
                )
                if counter_gap or tick_gap:
                    self.status.counter_gaps += 1
                    # Reconnects can begin with stale queued frames followed by
                    # one torn transition packet and a large jump to live data.
                    # Rebuild packet timing from the live side of that boundary,
                    # but keep the live waveform and its completed warm-up.
                    self.packet_clock.reset()
                    self.arrival_floor.reset()
                self._last_tick = ticks[-1]
                self._last_counter = int(decoded.counters[-1])
                self._last_packet_span = packet_span
                self.packet_clock.add(ticks[-1], message.received_perf_ns)
                self.arrival_floor.add(ticks[-1], message.received_perf_ns)
                batch = ExgBatch(
                    sensor_ticks=np.asarray(ticks, dtype=np.uint64),
                    counters=decoded.counters,
                    channels=decoded.channels,
                    received_perf_ns=message.received_perf_ns,
                )
            except AmbiguousTickGap as error:
                # Reject only the malformed/ambiguous packet. Clock exchange
                # failures and packet timing must never tear down a BLE link.
                self.status.last_error = str(error)
                self._publish_status()
                continue
            except ValueError as error:
                self.status.last_error = str(error)
                self._publish_status()
                continue
            self.status.timing_source = None
            self._publish_exg(batch)

    def _publish_exg(self, batch: ExgBatch) -> None:
        clock_fit = self.clock_fit()
        self.status.timing_source = clock_fit.source
        self.status.clock_ready = clock_fit.source == "sync"
        self.status.last_error = None
        self.status.protocol_ready = True
        self.status.packet_count += 1
        self.status.sample_count += batch.sample_count
        first_sample_index = self.waveform.append(batch)
        self.bus.publish("exg.samples", batch)
        self.bus.publish(
            "waveform.exg",
            IndexedExgBatch(
                first_sample_index,
                batch,
                anchor_epoch_ns(
                    self.display_epoch_anchor[0],
                    self.display_epoch_anchor[1],
                    clock_fit.pc_ns(int(batch.sensor_ticks[0])),
                ),
                anchor_epoch_ns(
                    self.display_epoch_anchor[0],
                    self.display_epoch_anchor[1],
                    batch.received_perf_ns,
                ),
            ),
        )
        self.bus.publish("waveform.status", self.waveform.metadata())
        if self.sessions is not None and self.sessions.state == "recording":
            try:
                self.sessions.record_batch(batch)
            except (SessionOverflow, SessionStateError) as error:
                self.status.last_error = str(error)
                self._schedule_interrupt(str(error))
        elif self.sessions is not None and self.sessions.state == "failed":
            reason = (
                self.sessions.active.failure_reason
                if self.sessions.active is not None
                else "recording failed"
            ) or "recording failed"
            self.status.last_error = reason
            self._schedule_interrupt(reason)
        self._publish_status()

    async def handle_disconnect(self, reason: str) -> None:
        await self._cancel_warmup_sync()
        await self._cancel_recording_sync()
        self.status.state = "disconnected"
        self.status.clock_ready = False
        self.status.protocol_ready = False
        self.status.last_error = reason
        self._publish_status()
        await self._interrupt_recording(reason)

    async def handle_retrying(self) -> None:
        self.status.state = "connecting"
        self.status.clock_ready = False
        self.status.protocol_ready = False
        self._publish_status()

    def readiness(self):
        from emg_receiver.recording.session import AcquisitionReadiness

        return AcquisitionReadiness(
            protocol=self.status.protocol_ready,
            clock=self.status.clock_ready,
            waveform=self.waveform.ready,
        )

    def _schedule_interrupt(self, reason: str) -> None:
        try:
            asyncio.get_running_loop().create_task(self._interrupt_recording(reason))
        except RuntimeError:
            pass

    def _update_clock_status(self) -> None:
        self.status.clock_ready = self.time_sync.ready and self.status.timing_source != HOST_SAMPLE_COUNTER
        if self.status.protocol_ready:
            self.status.timing_source = self.clock_fit().source
        self.status.sync_attempt_count = self.time_sync.attempt_count
        self.status.sync_success_count = self.time_sync.success_count
        if self.status.state not in {"disconnected", "connecting", "reconnecting", "stopped"}:
            self.status.state = "connected"
        self._publish_status()

    def clock_fit(self) -> ClockFit:
        """Prefer SY01/SR01, falling back to packet tick/arrival regression."""
        if self.status.timing_source == HOST_SAMPLE_COUNTER:
            return self.sample_clock.fit()
        if self.time_sync.ready:
            try:
                fit = self.time_sync.fit()
            except ValueError:
                pass
            else:
                # The firmware's TS01 ticks run ~0.9 s early against SR01
                # time (a tap on an electrode shows up at once), so place
                # samples by when packets actually arrive.
                return replace(fit, arrival_offset_ns=self.arrival_floor.offset_ns(fit))
        return self.packet_clock.fit()

    async def _interrupt_recording(self, reason: str) -> None:
        await self.interrupt_recording(reason)

    async def interrupt_recording(self, reason: str) -> None:
        """Finalize an active recording without requiring a final BLE exchange."""
        await self._cancel_recording_sync()
        if (
            self.sessions is not None
            and self.sessions.state in {"recording", "failed"}
            and self.epoch_anchor is not None
        ):
            try:
                clock_fit = self.clock_fit()
            except ValueError:
                return
            await self.sessions.interrupt(
                reason,
                clock_fit=clock_fit,
                epoch_anchor=self.epoch_anchor,
                observations=tuple(self.time_sync.observations),
            )

    def _publish_status(self) -> None:
        self.bus.publish("receiver.status", self.status.as_dict())
