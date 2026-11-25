from __future__ import annotations

import asyncio
import csv
import os
from pathlib import Path

from emg_receiver.plugins.base import PluginContext
from emg_receiver.web.waveform_stream import LivePreviewFilter
from .streaming import BaselineClassifier, SAMPLE_RATE


class BaselinePlugin:
    def __init__(self) -> None:
        self._classifier = BaselineClassifier()
        self._filter = LivePreviewFilter(
            sample_rate=SAMPLE_RATE, channel_count=2, low_hz=4.0, high_hz=40.0,
        )
        self._last_counter: int | None = None
        self._next_sample_index: int | None = None
        self._context: PluginContext | None = None
        self._subscription = None
        self._task: asyncio.Task | None = None
        self._output_file = None
        self._output_temp: Path | None = None
        self._writer = None
        self._recording_session = None

    async def start(self, context: PluginContext) -> None:
        self._context = context
        self._subscription = context.subscribe("waveform.exg", capacity=None)
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._subscription is not None:
            self._subscription.close()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        await self.on_session_stop(None)

    async def on_session_start(self, session) -> None:
        directory = Path(session.directory) / "plugins" / "baseline"
        directory.mkdir(parents=True, exist_ok=True)
        self._output_temp = directory / "predictions.csv.tmp"
        self._output_file = self._output_temp.open("w", newline="", encoding="utf-8")
        self._writer = csv.DictWriter(self._output_file, fieldnames=[
            "timestamp_ns", "sensor_tick", "state", "ch2_rms_mv", "ch3_rms_mv",
        ])
        self._writer.writeheader()
        self._recording_session = session

    async def on_session_stop(self, _session) -> None:
        if self._output_file is None:
            return
        self._output_file.flush()
        self._output_file.close()
        os.replace(self._output_temp, self._output_temp.with_name("predictions.csv"))
        self._output_file = None
        self._output_temp = None
        self._writer = None
        self._recording_session = None

    async def _run(self) -> None:
        try:
            while True:
                self.process_batch(await self._subscription.get())
        except asyncio.CancelledError:
            raise
        except Exception as error:
            self._context.report_error(error)

    def process_batch(self, indexed) -> list[dict]:
        batch = indexed.batch
        if self._last_counter is not None and (
            int(batch.counters[0]) != self._last_counter % SAMPLE_RATE + 1
            or indexed.first_sample_index != self._next_sample_index
        ):
            self._filter.reset()
            self._classifier.reset()
        filtered = self._filter.process(batch.channels[1:3])
        session = self._recording_session
        record_batch = self._writer is not None and (
            session.recording_started_perf_ns is not None
            and batch.received_perf_ns >= session.recording_started_perf_ns
            and (
                session.recording_stopped_perf_ns is None
                or batch.received_perf_ns <= session.recording_stopped_perf_ns
            )
        )
        results = []
        for index in range(batch.sample_count):
            prediction = self._classifier.push_sample(*filtered[:, index])
            if prediction is None:
                continue
            result = {
                "timestamp_ns": indexed.first_timestamp_ns + index * 1_000_000_000 // SAMPLE_RATE,
                "sensor_tick": int(batch.sensor_ticks[index]),
                **prediction,
            }
            results.append(result)
            self._context.publish("plugin.result.baseline", result)
            if record_batch:
                self._writer.writerow(result)
        self._last_counter = int(batch.counters[-1])
        self._next_sample_index = indexed.first_sample_index + batch.sample_count
        return results


def create_plugin() -> BaselinePlugin:
    return BaselinePlugin()
