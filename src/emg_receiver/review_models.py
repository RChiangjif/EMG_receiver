from __future__ import annotations

import asyncio
from collections import deque
import csv
import json
import math
from pathlib import Path
from typing import Callable

import numpy as np

from demo_model.artifacts_store import ARCHITECTURES, verify_run
from demo_model.dataset import WINDOW_HOP_SAMPLES, extract_features
from demo_model.models import NumpyModel
from demo_model.preprocessing import CausalExgPreprocessor
from demo_model.replay import TRIGGER_DISPLAY_OFFSET_NS, predict_session_series

from emg_receiver.review import ReviewService


def oof_log_losses(path: Path) -> dict[str, float]:
    totals: dict[str, list[float | int]] = {}
    with path.open(newline="", encoding="utf-8") as source:
        for row in csv.DictReader(source):
            probability = min(1.0 - 1e-15, max(1e-15, float(row["rising_probability"])))
            loss = -math.log(probability) if int(row["actual_label"]) else -math.log1p(-probability)
            total = totals.setdefault(row["architecture"], [0.0, 0])
            total[0] += loss
            total[1] += 1
    return {architecture: total / count for architecture, (total, count) in totals.items()}


class ReviewModelService:
    """Checksum-verified model catalog plus non-recording live/replay inference."""

    def __init__(
        self,
        bus,
        review: ReviewService,
        artifacts_root: str | Path,
        *,
        replay_fn: Callable = predict_session_series,
    ) -> None:
        self.bus = bus
        self.review = review
        self.artifacts_root = Path(artifacts_root)
        self._replay_fn = replay_fn
        self._models = self._discover()
        self._enabled: dict[str, NumpyModel] = {}
        self._cache: dict[tuple[str, str], dict] = {}
        self._cache_tasks: dict[tuple[str, str], asyncio.Task] = {}
        self._subscription = None
        self._task: asyncio.Task | None = None
        self._preprocessor = CausalExgPreprocessor()
        self._filtered: deque[np.ndarray] = deque(maxlen=250)
        self._filtered_count = 0
        self._last_counter: int | None = None
        self._last_trigger: dict[str, int] = {}

    def _discover(self) -> dict[str, dict]:
        catalog: dict[str, dict] = {}
        runs_root = self.artifacts_root / "runs"
        if not runs_root.is_dir():
            return catalog
        for run_path in sorted(runs_root.iterdir()):
            if not run_path.is_dir() or run_path.name.startswith("."):
                continue
            try:
                record = verify_run(run_path)
                losses = oof_log_losses(
                    record.path / record.manifest["reports"]["oof_predictions.csv"]
                )
                run_metrics = json.loads(
                    (record.path / record.manifest["reports"]["metrics.json"]).read_text(
                        encoding="utf-8"
                    )
                )["architectures"]
                for architecture in ARCHITECTURES:
                    relative_path = record.manifest["models"][architecture]
                    model_path = record.path / relative_path
                    model = NumpyModel.load(model_path)
                    model_id = f"{record.run_id}--{architecture}"
                    catalog[model_id] = {
                        "model_id": model_id,
                        "run_id": record.run_id,
                        "architecture": architecture,
                        "window_samples": model.window_samples,
                        "window_seconds": model.window_samples / model.sample_rate,
                        "threshold": model.decision_threshold,
                        "oof_log_loss": losses[architecture],
                        "oof_event_f1": float(run_metrics[architecture]["event_f1"]),
                        "cooldown_ns": model.cooldown_ns,
                        "filename": f"{record.run_id}/{relative_path}",
                        "path": model_path,
                        "verified": True,
                    }
            except (OSError, ValueError, KeyError):
                continue
        return catalog

    @property
    def enabled_model_ids(self) -> tuple[str, ...]:
        return tuple(sorted(self._enabled))

    def list_models(self) -> list[dict]:
        return [
            {**{key: value for key, value in item.items() if key != "path"},
             "enabled": model_id in self._enabled}
            for model_id, item in sorted(self._models.items())
        ]

    def event_streams(self) -> tuple[str, ...]:
        return tuple(f"plugin.result.sit_to_stand.{model_id}" for model_id in self._models)

    def _item(self, model_id: str) -> dict:
        try:
            return self._models[model_id]
        except KeyError as error:
            raise KeyError("review model not found") from error

    async def set_enabled(self, model_id: str, enabled: bool) -> dict:
        item = self._item(model_id)
        if enabled:
            if model_id not in self._enabled:
                self._enabled[model_id] = NumpyModel.load(item["path"])
            if self._task is None:
                self._preprocessor = CausalExgPreprocessor()
                self._filtered.clear()
                self._filtered_count = 0
                self._last_counter = None
                self._subscription = self.bus.subscribe("waveform.exg", capacity=8)
                self._task = asyncio.create_task(self._run())
        else:
            self._enabled.pop(model_id, None)
            self._last_trigger.pop(model_id, None)
            if not self._enabled:
                await self._stop_live()
        return next(model for model in self.list_models() if model["model_id"] == model_id)

    async def replay(self, session_key: str, model_id: str) -> dict:
        item = self._item(model_id)
        session_path = self.review.session_path(session_key)
        cache_key = (session_key, model_id)
        if cache_key in self._cache:
            return self._cache[cache_key]
        task = self._cache_tasks.get(cache_key)
        if task is None:
            task = asyncio.create_task(asyncio.to_thread(
                self._replay_fn, item["path"], session_path,
            ))
            self._cache_tasks[cache_key] = task
        try:
            value = await task
        finally:
            self._cache_tasks.pop(cache_key, None)
        value = {"model_id": model_id, **value}
        self._cache[cache_key] = value
        return value

    async def shutdown(self) -> None:
        self._enabled.clear()
        await self._stop_live()
        tasks = tuple(self._cache_tasks.values())
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._cache_tasks.clear()

    async def _stop_live(self) -> None:
        if self._subscription is not None:
            self._subscription.close()
            self._subscription = None
        if self._task is not None:
            task, self._task = self._task, None
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _run(self) -> None:
        try:
            while True:
                indexed = await self._subscription.get()
                self.process_batch(indexed)
        except asyncio.CancelledError:
            raise

    def process_batch(self, indexed) -> list[dict]:
        results = []
        batch = indexed.batch
        for index in range(batch.sample_count):
            counter = int(batch.counters[index])
            if self._last_counter is not None and counter != self._last_counter % 250 + 1:
                self._filtered.clear()
                self._filtered_count = 0
            filtered = self._preprocessor.push(batch.channels[:, index], counter)
            self._last_counter = counter
            if filtered is None:
                continue
            self._filtered.append(filtered)
            self._filtered_count += 1
            if self._filtered_count % WINDOW_HOP_SAMPLES:
                continue
            timestamp_ns = indexed.first_timestamp_ns + index * 1_000_000_000 // 250
            for model_id, model in tuple(self._enabled.items()):
                if len(self._filtered) < model.window_samples:
                    continue
                window = np.asarray(tuple(self._filtered)[-model.window_samples:]).T
                inputs = window if model.architecture == "cnn" else extract_features(
                    window, window_samples=model.window_samples,
                )
                probability = float(model.predict_proba(inputs)[0, 1])
                triggered = probability >= model.decision_threshold and (
                    model_id not in self._last_trigger
                    or timestamp_ns - self._last_trigger[model_id] >= model.cooldown_ns
                )
                trigger_timestamp_ns = None
                if triggered:
                    self._last_trigger[model_id] = timestamp_ns
                    trigger_timestamp_ns = timestamp_ns + TRIGGER_DISPLAY_OFFSET_NS
                result = {
                    "timestamp_ns": timestamp_ns,
                    "rising_probability": probability,
                    "threshold": model.decision_threshold,
                    "triggered": triggered,
                    "trigger_timestamp_ns": trigger_timestamp_ns,
                    "architecture": model.architecture,
                }
                self.bus.publish(f"plugin.result.sit_to_stand.{model_id}", result)
                results.append({"model_id": model_id, **result})
        return results
