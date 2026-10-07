from __future__ import annotations

import asyncio
import time

from emg_receiver.core.protocol import RX_UUID, SyncResponse, build_sync_request
from emg_receiver.core.time_sync import (
    AmbiguousTickGap,
    SyncConfig,
    SyncObservation,
    TickUnwrapper,
    fit_clock,
)


class TimeSyncRuntime:
    def __init__(
        self,
        config: SyncConfig,
        tick_unwrapper: TickUnwrapper | None = None,
    ) -> None:
        self.config = config
        self.tick_unwrapper = tick_unwrapper or TickUnwrapper(config.sensor_tick_hz)
        self.observations: list[SyncObservation] = []
        self.ready = False
        self.attempt_count = 0
        self.success_count = 0
        self._next_sync_id = 0
        self._pending: dict[int, tuple[asyncio.AbstractEventLoop, asyncio.Future]] = {}
        self._burst_lock = asyncio.Lock()

    def reset(self, tick_unwrapper: TickUnwrapper | None = None) -> None:
        for loop, future in self._pending.values():
            if not future.done():
                loop.call_soon_threadsafe(future.cancel)
        self._pending.clear()
        self.observations = []
        self.ready = False
        self.attempt_count = 0
        self.success_count = 0
        self.tick_unwrapper = tick_unwrapper or TickUnwrapper(self.config.sensor_tick_hz)

    def handle_response(self, response: SyncResponse) -> bool:
        pending = self._pending.get(response.sync_id)
        if pending is None:
            return False
        loop, future = pending

        def complete() -> None:
            if not future.done():
                future.set_result(response)

        loop.call_soon_threadsafe(complete)
        return True

    async def exchange(self, client, burst_id: int) -> SyncObservation:
        sync_id = self._next_sync_id & 0xFFFF
        self._next_sync_id += 1
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        self._pending[sync_id] = (loop, future)
        p1 = time.perf_counter_ns()
        try:
            await client.write_gatt_char(
                RX_UUID,
                build_sync_request(sync_id),
                response=False,
            )
            response = await asyncio.wait_for(
                future,
                timeout=self.config.response_timeout_ms / 1000,
            )
            m2, m3 = self._unwrap_response(response)
            return SyncObservation(sync_id, p1, m2, m3, response.received_perf_ns, burst_id)
        finally:
            self._pending.pop(sync_id, None)

    async def run_burst(self, client, *, count: int, burst_id: int) -> list[SyncObservation]:
        completed = []
        async with self._burst_lock:
            for index in range(count):
                self.attempt_count += 1
                try:
                    observation = await self.exchange(client, burst_id)
                    completed.append(observation)
                    self.success_count += 1
                except (asyncio.TimeoutError, AmbiguousTickGap, OSError, ValueError):
                    pass
                if index + 1 < count:
                    await asyncio.sleep(self.config.exchange_interval_ms / 1000)
        self.observations.extend(completed)
        try:
            fitted = self.fit()
            # One valid exchange already supplies an offset at the nominal tick
            # rate. More exchanges improve the fit, but are never a prerequisite
            # for receiving or recording the signal.
            self.ready = fitted.accepted_count > 0
        except ValueError:
            self.ready = False
        return completed

    def fit(self):
        return fit_clock(
            self.observations,
            self.config.lowest_rtt_fraction,
            self.config.sensor_tick_hz,
        )

    def _unwrap_response(self, response: SyncResponse) -> tuple[int, int]:
        m2_raw = response.m2
        m3_raw = response.m3
        if not 0 <= m3_raw < 1 << 24:
            raise AmbiguousTickGap("Sync response contains a non-24-bit tick")
        projection_ns = response.received_perf_ns
        if self.tick_unwrapper.latest_host_ns is not None:
            projection_ns = max(projection_ns, self.tick_unwrapper.latest_host_ns)
        m2 = self.tick_unwrapper.project(m2_raw, projection_ns)
        service_ticks = (m3_raw - m2_raw) & ((1 << 24) - 1)
        if service_ticks >= 1 << 23:
            raise AmbiguousTickGap("Sync response tick interval is ambiguous")
        m3 = m2 + service_ticks
        if self.tick_unwrapper.latest is None or m3 > self.tick_unwrapper.latest:
            self.tick_unwrapper.latest = m3
            self.tick_unwrapper.latest_host_ns = projection_ns
        return m2, m3
