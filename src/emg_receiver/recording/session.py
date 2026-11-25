from __future__ import annotations

import asyncio
import csv
from dataclasses import asdict, dataclass, field
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import time
from typing import Any, Iterable

from emg_receiver.core.models import ExgBatch
from emg_receiver.core.time_sync import ClockFit, HOST_SAMPLE_COUNTER, SyncObservation, anchor_epoch_ns
from emg_receiver.plugins.base import Plugin, PluginManifest


class SessionStateError(RuntimeError):
    pass


class SessionOverflow(RuntimeError):
    pass


@dataclass(frozen=True)
class AcquisitionReadiness:
    protocol: bool
    clock: bool
    waveform: bool

    def require_ready(self) -> None:
        missing = [
            name
            for name, ready in (
                ("protocol", self.protocol),
                ("waveform", self.waveform),
            )
            if not ready
        ]
        if missing:
            raise SessionStateError(f"acquisition is not ready: {', '.join(missing)}")


@dataclass
class SessionContext:
    session_id: str
    directory: Path
    started_epoch_ns: int
    started_time: str
    settings: dict[str, Any]
    plugins: tuple[PluginManifest, ...]
    recording_active: bool = False
    recording_started_perf_ns: int | None = None
    recording_stopped_perf_ns: int | None = None
    stopped_epoch_ns: int | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    failure_reason: str | None = None


class SessionManager:
    def __init__(
        self,
        sessions_root: str | Path,
        *,
        channel_indices: tuple[int, ...] = (0,),
        writer_queue_capacity: int = 256,
    ) -> None:
        self._validate_channel_indices(channel_indices)
        if writer_queue_capacity <= 0:
            raise ValueError("writer queue capacity must be positive")
        self.sessions_root = Path(sessions_root)
        self.channel_indices = channel_indices
        self.writer_queue_capacity = writer_queue_capacity
        self.state = "idle"
        self.active: SessionContext | None = None
        self._participants: tuple[tuple[PluginManifest, Plugin], ...] = ()
        self._started_participants: list[tuple[PluginManifest, Plugin]] = []
        self._queue: asyncio.Queue[ExgBatch | None] | None = None
        self._writer_task: asyncio.Task[None] | None = None
        self._raw_path: Path | None = None
        self._raw_file = None
        self._raw_writer = None
        self._writer_error: Exception | None = None

    def set_channel_indices(self, channel_indices: tuple[int, ...]) -> None:
        if self.state != "idle":
            raise SessionStateError("recording channels are locked while recording")
        self._validate_channel_indices(channel_indices)
        self.channel_indices = tuple(channel_indices)

    async def start(
        self,
        readiness: AcquisitionReadiness,
        *,
        participants: Iterable[tuple[PluginManifest, Plugin]] = (),
        settings: dict[str, Any] | None = None,
        started_at: datetime | None = None,
        started_epoch_ns: int | None = None,
    ) -> SessionContext:
        if self.state != "idle":
            raise SessionStateError("a session is already active")
        readiness.require_ready()
        started_at = started_at or datetime.now().astimezone()
        if started_at.tzinfo is None:
            started_at = started_at.astimezone()
        if started_epoch_ns is None:
            started_epoch_ns = (
                round(started_at.timestamp() * 1_000_000_000)
                if started_at is not None
                else time.time_ns()
            )
        participant_tuple = tuple(participants)
        self.sessions_root.mkdir(parents=True, exist_ok=True)
        session_directory = self._create_session_directory(started_at)
        context = SessionContext(
            session_id=session_directory.name,
            directory=session_directory,
            started_epoch_ns=started_epoch_ns,
            started_time=started_at.isoformat(timespec="milliseconds"),
            settings={
                key: value
                for key, value in (settings or {}).items()
                if key != "waveform_filter"
            },
            plugins=tuple(item[0] for item in participant_tuple),
        )
        self.active = context
        self._participants = participant_tuple
        self._started_participants = []
        self._writer_error = None
        self.state = "starting"
        try:
            (session_directory / "exg").mkdir()
            (session_directory / "plugins").mkdir()
            self._raw_path = session_directory / "exg" / "samples.raw.csv.tmp"
            self._raw_file = self._raw_path.open("w", newline="", encoding="utf-8")
            self._raw_writer = csv.writer(self._raw_file)
            self._raw_writer.writerow(
                ["sensor_tick", "counter"]
                + [f"CH{index + 1}" for index in range(4)]
            )
            self._queue = asyncio.Queue(maxsize=self.writer_queue_capacity)
            self._writer_task = asyncio.create_task(self._writer_loop())
            self._write_event("session.starting", "session", {})
            for manifest, plugin in participant_tuple:
                await plugin.on_session_start(context)
                self._started_participants.append((manifest, plugin))
            # Commit one shared, event-loop-atomic recording boundary only after
            # every participant is armed. Camera recording and EXG ingestion
            # both become active at this transition.
            context.recording_started_perf_ns = time.perf_counter_ns()
            context.started_epoch_ns = time.time_ns()
            context.started_time = datetime.now().astimezone().isoformat(
                timespec="milliseconds"
            )
            context.recording_active = True
            self.state = "recording"
            self._write_manifest("recording")
            self._write_event("session.recording", "session", {})
            return context
        except Exception:
            await self._rollback_start()
            raise

    def record_batch(self, batch: ExgBatch) -> None:
        if self.state != "recording" or self._queue is None:
            raise SessionStateError("no recording session accepts EXG data")
        try:
            self._queue.put_nowait(batch)
        except asyncio.QueueFull as error:
            self.state = "failed"
            if self.active is not None:
                self.active.failure_reason = "EXG writer queue overflow"
            raise SessionOverflow("EXG writer queue overflow") from error

    async def stop(
        self,
        *,
        clock_fit: ClockFit,
        epoch_anchor: tuple[int, int],
        observations: Iterable[SyncObservation] = (),
    ) -> SessionContext:
        return await self._finish(
            final_state="completed",
            reason=None,
            clock_fit=clock_fit,
            epoch_anchor=epoch_anchor,
            observations=tuple(observations),
        )

    def close_recording_window(self) -> SessionContext:
        """Atomically close the shared camera/EXG recording window."""
        if self.active is None or self.state not in {"recording", "failed", "stopping"}:
            raise SessionStateError("no active session to stop")
        context = self.active
        if context.recording_stopped_perf_ns is None:
            context.recording_stopped_perf_ns = time.perf_counter_ns()
            context.stopped_epoch_ns = time.time_ns()
        context.recording_active = False
        self.state = "stopping"
        return context

    async def interrupt(
        self,
        reason: str,
        *,
        clock_fit: ClockFit,
        epoch_anchor: tuple[int, int],
        observations: Iterable[SyncObservation] = (),
    ) -> SessionContext:
        return await self._finish(
            final_state="interrupted",
            reason=reason,
            clock_fit=clock_fit,
            epoch_anchor=epoch_anchor,
            observations=tuple(observations),
        )

    def add_warning(self, source: str, message: str) -> None:
        if self.active is None:
            return
        warning = {"source": source, "message": message, "timestamp_ns": time.time_ns()}
        self.active.warnings.append(warning)
        self._write_event("session.warning", source, {"message": message})

    async def _finish(
        self,
        *,
        final_state: str,
        reason: str | None,
        clock_fit: ClockFit,
        epoch_anchor: tuple[int, int],
        observations: tuple[SyncObservation, ...],
    ) -> SessionContext:
        if self.active is None or self.state not in {"recording", "failed", "stopping"}:
            raise SessionStateError("no active session to stop")
        context = self.close_recording_window()
        if reason is not None:
            context.failure_reason = reason
        await self._drain_writer()
        if self._writer_error is not None:
            writer_reason = f"EXG writer failed: {self._writer_error}"
            self.add_warning("exg", writer_reason)
            if final_state == "completed":
                final_state = "interrupted"
                reason = writer_reason
            elif reason is None:
                reason = writer_reason
            context.failure_reason = reason
        for manifest, plugin in reversed(self._started_participants):
            try:
                await plugin.on_session_stop(context)
            except Exception as error:
                self.add_warning(manifest.id, f"recording finalization failed: {error}")
        self._finalize_samples(clock_fit, epoch_anchor)
        self._write_time_sync(clock_fit, observations)
        self._write_event(f"session.{final_state}", "session", {"reason": reason})
        self._write_manifest(final_state, stopped_epoch_ns=context.stopped_epoch_ns)
        self.state = "idle"
        self.active = None
        self._participants = ()
        self._started_participants = []
        return context

    async def _writer_loop(self) -> None:
        assert self._queue is not None
        assert self._raw_writer is not None
        assert self._raw_file is not None
        while True:
            batch = await self._queue.get()
            try:
                if batch is None:
                    break
                if self._writer_error is None:
                    try:
                        for sample_index in range(batch.sample_count):
                            self._raw_writer.writerow(
                                [
                                    int(batch.sensor_ticks[sample_index]),
                                    int(batch.counters[sample_index]),
                                ]
                                + [
                                    repr(float(batch.channels[channel, sample_index]))
                                    for channel in range(4)
                                ]
                            )
                    except Exception as error:
                        self._writer_error = error
                        self.state = "failed"
                        if self.active is not None:
                            self.active.failure_reason = f"EXG writer failed: {error}"
            finally:
                self._queue.task_done()
        try:
            self._raw_file.flush()
        except Exception as error:
            self._writer_error = self._writer_error or error
            self.state = "failed"
            if self.active is not None:
                self.active.failure_reason = f"EXG writer failed: {self._writer_error}"
        finally:
            self._raw_file.close()

    async def _drain_writer(self) -> None:
        if self._queue is None or self._writer_task is None:
            return
        await self._queue.join()
        await self._queue.put(None)
        await self._writer_task
        self._writer_task = None

    def _finalize_samples(self, clock_fit: ClockFit, epoch_anchor: tuple[int, int]) -> None:
        assert self.active is not None
        assert self._raw_path is not None
        output_path = self.active.directory / "exg" / "samples.csv"
        temporary_path = output_path.with_suffix(".csv.tmp")
        with self._raw_path.open(newline="", encoding="utf-8") as source, temporary_path.open(
            "w", newline="", encoding="utf-8"
        ) as destination:
            reader = csv.reader(source)
            writer = csv.writer(destination)
            header = next(reader)
            writer.writerow(["timestamp_ns", *header])
            for row in reader:
                tick = int(row[0])
                perf_ns = clock_fit.pc_ns(tick)
                timestamp_ns = anchor_epoch_ns(epoch_anchor[0], epoch_anchor[1], perf_ns)
                writer.writerow([timestamp_ns, *row])
        os.replace(temporary_path, output_path)
        self._raw_path.unlink()

    def _write_time_sync(
        self,
        clock_fit: ClockFit,
        observations: tuple[SyncObservation, ...],
    ) -> None:
        assert self.active is not None
        payload = {
            "synchronized": clock_fit.source == "sync",
            "sensor_tick_kind": "sample_counter" if clock_fit.source == HOST_SAMPLE_COUNTER else "device_rtc",
            "fit": {
                "ns_per_tick": clock_fit.ns_per_tick,
                "tick_origin": clock_fit.tick_origin,
                "pc_origin_ns": clock_fit.pc_origin_ns,
                "accepted_count": clock_fit.accepted_count,
                "nominal_ns_per_tick": clock_fit.nominal_ns_per_tick,
                "skew_ppm": clock_fit.skew_ppm,
                "source": clock_fit.source,
                "arrival_offset_ns": clock_fit.arrival_offset_ns,
            },
            "observations": [asdict(observation) for observation in observations],
        }
        self._atomic_json(self.active.directory / "exg" / "time_sync.json", payload)

    def _write_manifest(self, state: str, stopped_epoch_ns: int | None = None) -> None:
        assert self.active is not None
        payload = {
            "schema_version": 1,
            "session_id": self.active.session_id,
            "state": state,
            "started_epoch_ns": self.active.started_epoch_ns,
            "started_time": self.active.started_time,
            "stopped_epoch_ns": stopped_epoch_ns,
            "recording_started_perf_ns": self.active.recording_started_perf_ns,
            "recording_stopped_perf_ns": self.active.recording_stopped_perf_ns,
            "settings": self.active.settings,
            "channels": [f"CH{index + 1}" for index in self.channel_indices],
            "plugins": [
                {"id": item.id, "name": item.name, "version": item.version}
                for item in self.active.plugins
            ],
            "outputs": ["exg/samples.csv", "exg/time_sync.json", "events.ndjson"],
            "warnings": self.active.warnings,
            "failure_reason": self.active.failure_reason,
        }
        self._atomic_json(self.active.directory / "session.json", payload)

    def _write_event(self, event_type: str, source: str, payload: dict[str, Any]) -> None:
        if self.active is None:
            return
        event = {
            "type": event_type,
            "timestamp_ns": time.time_ns(),
            "source": source,
            "payload": payload,
        }
        with (self.active.directory / "events.ndjson").open("a", encoding="utf-8") as output:
            json.dump(event, output, ensure_ascii=False, separators=(",", ":"))
            output.write("\n")

    async def _rollback_start(self) -> None:
        context = self.active
        for _manifest, plugin in reversed(self._started_participants):
            try:
                await plugin.on_session_stop(context)
            except Exception:
                pass
        if self._writer_task is not None:
            self._writer_task.cancel()
            try:
                await self._writer_task
            except asyncio.CancelledError:
                pass
        if self._raw_file is not None and not self._raw_file.closed:
            self._raw_file.close()
        if context is not None:
            shutil.rmtree(context.directory, ignore_errors=True)
        self.state = "idle"
        self.active = None
        self._participants = ()
        self._started_participants = []
        self._queue = None
        self._writer_task = None

    def _create_session_directory(self, started_at: datetime) -> Path:
        prefix = started_at.strftime("%Y%m%d_%H%M%S")
        sequence = 1
        while True:
            candidate = self.sessions_root / f"{prefix}_{sequence}"
            try:
                candidate.mkdir()
                return candidate
            except FileExistsError:
                sequence += 1

    @staticmethod
    def _atomic_json(path: Path, payload: dict[str, Any]) -> None:
        temporary_path = path.with_suffix(path.suffix + ".tmp")
        with temporary_path.open("w", encoding="utf-8") as output:
            json.dump(payload, output, ensure_ascii=False, indent=2)
            output.write("\n")
        os.replace(temporary_path, path)

    @staticmethod
    def _validate_channel_indices(channel_indices: tuple[int, ...]) -> None:
        if (
            len(set(channel_indices)) != len(channel_indices)
            or any(type(index) is not int or index not in range(4) for index in channel_indices)
        ):
            raise ValueError("recording channels must be unique values from 0 to 3")
