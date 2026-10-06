from __future__ import annotations

import asyncio
import csv
import os
from pathlib import Path

from emg_receiver.plugins.base import PluginContext
from .streaming import StreamingClassifier


class EmgHandStatePlugin:
    def __init__(self, *, model=None) -> None:
        self._model = model
        self._classifier = None
        self._context: PluginContext | None = None
        self._subscription = None
        self._task: asyncio.Task[None] | None = None
        self._last_counter: int | None = None
        self._output_file = None
        self._writer = None
        self._output_temp: Path | None = None

    async def start(self, context: PluginContext) -> None:
        self._context = context
        if self._model is None:
            from .hand_model import HandStateModel

            model_setting = context.settings.get("model")
            model_path = (
                Path(model_setting).expanduser()
                if model_setting
                else Path(__file__).with_name("assets") / "hand_state_model.npz"
            )
            self._model = HandStateModel.load(model_path)
        self._classifier = StreamingClassifier(self._model)
        self._subscription = context.subscribe("waveform.exg", capacity=8)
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
        if self._output_file is not None:
            await self.on_session_stop(None)

    async def on_session_start(self, session) -> None:
        directory = Path(session.directory) / "plugins" / "emg_hand_state"
        directory.mkdir(parents=True, exist_ok=True)
        self._output_temp = directory / "predictions.csv.tmp"
        self._output_file = self._output_temp.open("w", newline="", encoding="utf-8")
        self._writer = csv.writer(self._output_file)
        self._writer.writerow([
            "timestamp_ns", "sensor_tick", "state", "confidence",
            "paper_probability", "stone_probability",
        ])

    async def on_session_stop(self, _session) -> None:
        if self._output_file is None or self._output_temp is None:
            return
        self._output_file.flush()
        self._output_file.close()
        os.replace(self._output_temp, self._output_temp.with_name("predictions.csv"))
        self._output_file = None
        self._writer = None
        self._output_temp = None

    async def _run(self) -> None:
        try:
            while True:
                batch = await self._subscription.get()
                self.process_batch(batch)
        except asyncio.CancelledError:
            raise
        except Exception as error:
            if self._context is not None:
                self._context.report_error(error)

    def process_batch(self, indexed) -> list[dict]:
        if self._classifier is None or self._context is None:
            raise RuntimeError("EXG hand-state plugin is not started")
        batch = indexed.batch
        first_counter = int(batch.counters[0])
        if self._last_counter is not None and first_counter != self._last_counter % 250 + 1:
            self._classifier.reset()
        results = []
        for index in range(batch.sample_count):
            counter = int(batch.counters[index])
            if index and counter != int(batch.counters[index - 1]) % 250 + 1:
                self._classifier.reset()
            prediction = self._classifier.push_sample(float(batch.channels[0, index]))
            if prediction is None:
                continue
            result = {
                "timestamp_ns": (
                    indexed.first_timestamp_ns + index * 1_000_000_000 // 250
                ),
                "sensor_tick": int(batch.sensor_ticks[index]),
                "state": prediction.state,
                "confidence": prediction.confidence,
                "probabilities": prediction.probabilities.tolist(),
            }
            results.append(result)
            self._context.publish("plugin.result.emg_hand_state", result)
            if self._writer is not None:
                self._writer.writerow([
                    result["timestamp_ns"],
                    result["sensor_tick"],
                    result["state"],
                    result["confidence"],
                    result["probabilities"][0],
                    result["probabilities"][1],
                ])
        self._last_counter = int(batch.counters[-1])
        return results


def create_plugin() -> EmgHandStatePlugin:
    return EmgHandStatePlugin()
