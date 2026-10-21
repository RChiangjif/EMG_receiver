import asyncio
import csv
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from emg_receiver.constants import DEFAULT_DEVICE_NAME
from emg_receiver.core.models import ExgBatch
from emg_receiver.core.time_sync import ClockFit, SyncObservation
from emg_receiver.plugins.base import PluginManifest
from emg_receiver.recording.session import (
    AcquisitionReadiness,
    SessionManager,
    SessionOverflow,
    SessionStateError,
)


class FakeRecordingPlugin:
    def __init__(self, *, fail_start=False, fail_stop=False):
        self.fail_start = fail_start
        self.fail_stop = fail_stop
        self.started = False
        self.stopped = False
        self.recording_active_on_start = None

    async def on_session_start(self, session):
        if self.fail_start:
            raise RuntimeError("camera writer failed")
        self.started = True
        self.recording_active_on_start = session.recording_active

    async def on_session_stop(self, _session):
        self.stopped = True
        if self.fail_stop:
            raise RuntimeError("camera finalize failed")


class FailingWriter:
    def writerow(self, _row):
        raise OSError("disk full")


def manifest(plugin_id: str) -> PluginManifest:
    return PluginManifest(
        id=plugin_id,
        name=plugin_id,
        version="1.0",
        supports_recording=True,
    )


def batch() -> ExgBatch:
    return ExgBatch(
        sensor_ticks=np.array([1_000, 1_100], dtype=np.uint64),
        counters=np.array([1, 2], dtype=np.uint8),
        channels=np.array([
            [0.1, 0.2],
            [1.1, 1.2],
            [2.1, 2.2],
            [3.1, 3.2],
        ]),
        received_perf_ns=50,
    )


READY = AcquisitionReadiness(protocol=True, clock=True, waveform=True)


class SessionManagerTests(unittest.IsolatedAsyncioTestCase):
    async def test_display_filter_is_not_saved_in_recording_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory)
            settings = {
                "device_name": DEFAULT_DEVICE_NAME,
                "waveform_filter": {"low_hz": 20.0, "high_hz": 100.0},
            }
            session = await manager.start(READY, settings=settings)
            self.assertEqual(session.settings, {"device_name": DEFAULT_DEVICE_NAME})
            self.assertIn("waveform_filter", settings)
            recording = json.loads((session.directory / "session.json").read_text())
            self.assertEqual(recording["settings"], session.settings)
            await manager.stop(
                clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000)
            )
            completed = json.loads((session.directory / "session.json").read_text())
            self.assertEqual(completed["settings"], {"device_name": DEFAULT_DEVICE_NAME})

    async def test_plugins_are_armed_before_shared_recording_window_opens(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = FakeRecordingPlugin()
            manager = SessionManager(directory)

            session = await manager.start(
                READY,
                participants=((manifest("camera"), plugin),),
            )

            self.assertFalse(plugin.recording_active_on_start)
            self.assertTrue(session.recording_active)
            self.assertIsNotNone(session.recording_started_perf_ns)

            manager.close_recording_window()
            self.assertFalse(session.recording_active)
            self.assertIsNotNone(session.recording_stopped_perf_ns)
            self.assertEqual(manager.state, "stopping")

            await manager.stop(
                clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000)
            )

    async def test_recording_csv_always_contains_all_four_channels(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory, channel_indices=(0,))
            manager.set_channel_indices((1, 3))
            session = await manager.start(READY)
            manager.record_batch(batch())
            await manager.stop(
                clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000)
            )
            with (session.directory / "exg/samples.csv").open(newline="") as source:
                rows = list(csv.reader(source))
            self.assertEqual(
                rows[0],
                [
                    "timestamp_ns",
                    "sensor_tick",
                    "counter",
                    "CH1",
                    "CH2",
                    "CH3",
                    "CH4",
                ],
            )
            self.assertEqual(rows[1][3:], ["0.1", "1.1", "2.1", "3.1"])

            manager.set_channel_indices(())
            empty_session = await manager.start(READY)
            manager.record_batch(batch())
            await manager.stop(
                clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000)
            )
            with (empty_session.directory / "exg/samples.csv").open(
                newline=""
            ) as source:
                header = next(csv.reader(source))
            self.assertEqual(
                header,
                [
                    "timestamp_ns",
                    "sensor_tick",
                    "counter",
                    "CH1",
                    "CH2",
                    "CH3",
                    "CH4",
                ],
            )

    async def test_channel_selection_is_locked_during_recording(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory)
            await manager.start(READY)

            with self.assertRaisesRegex(SessionStateError, "recording"):
                manager.set_channel_indices((1,))

            await manager.stop(
                clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000)
            )

    async def test_start_allows_packet_clock_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory)
            session = await manager.start(
                AcquisitionReadiness(protocol=True, clock=False, waveform=True)
            )
            self.assertEqual(manager.state, "recording")
            await manager.stop(
                clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000)
            )
            self.assertTrue(session.directory.exists())

    async def test_session_ids_are_unique_for_the_same_start_time(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory)
            now = datetime(2026, 10, 4, 12, 0, tzinfo=timezone.utc)
            first = await manager.start(READY, started_at=now)
            await manager.stop(clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000))
            second = await manager.start(READY, started_at=now)

            self.assertEqual(first.directory.name, "20261004_120000_1")
            self.assertEqual(second.directory.name, "20261004_120000_2")
            await manager.stop(clock_fit=clock_fit(), epoch_anchor=(1_000_000_000, 5_000_000))

    async def test_plugin_start_failure_rolls_back_started_plugins_and_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            first = FakeRecordingPlugin()
            second = FakeRecordingPlugin(fail_start=True)
            manager = SessionManager(directory)

            with self.assertRaisesRegex(RuntimeError, "camera writer failed"):
                await manager.start(
                    READY,
                    participants=((manifest("first"), first), (manifest("second"), second)),
                )

            self.assertTrue(first.stopped)
            self.assertEqual(manager.state, "idle")
            self.assertEqual(list(Path(directory).iterdir()), [])

    async def test_stop_writes_final_csv_clock_json_and_completed_manifest(self):
        with tempfile.TemporaryDirectory() as directory:
            plugin = FakeRecordingPlugin()
            manager = SessionManager(directory, channel_indices=(0, 2))
            session = await manager.start(
                READY,
                participants=((manifest("detector"), plugin),),
                settings={"device_name": DEFAULT_DEVICE_NAME},
            )
            manager.record_batch(batch())
            await asyncio.sleep(0)

            await manager.stop(
                clock_fit=clock_fit(),
                epoch_anchor=(1_000_000_000, 5_000_000),
                observations=(SyncObservation(1, 4, 1_000, 1_000, 6, 0),),
            )

            with (session.directory / "exg" / "samples.csv").open(newline="") as source:
                rows = list(csv.reader(source))
            self.assertEqual(
                rows[0],
                [
                    "timestamp_ns",
                    "sensor_tick",
                    "counter",
                    "CH1",
                    "CH2",
                    "CH3",
                    "CH4",
                ],
            )
            self.assertEqual(rows[1][:3], ["1000000000", "1000", "1"])
            self.assertEqual(rows[2][:3], ["1001000000", "1100", "2"])
            sync = json.loads((session.directory / "exg" / "time_sync.json").read_text())
            self.assertEqual(sync["fit"]["accepted_count"], 8)
            state = json.loads((session.directory / "session.json").read_text())
            self.assertEqual(state["schema_version"], 1)
            self.assertEqual(state["state"], "completed")
            self.assertEqual(state["plugins"][0]["id"], "detector")
            self.assertTrue(plugin.stopped)
            self.assertEqual(list(session.directory.rglob("*.tmp")), [])

    async def test_interrupt_marks_manifest_and_keeps_finalized_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory)
            session = await manager.start(READY)
            manager.record_batch(batch())
            await asyncio.sleep(0)

            await manager.interrupt(
                "BLE disconnected",
                clock_fit=clock_fit(),
                epoch_anchor=(1_000_000_000, 5_000_000),
            )

            state = json.loads((session.directory / "session.json").read_text())
            self.assertEqual(state["state"], "interrupted")
            self.assertEqual(state["failure_reason"], "BLE disconnected")
            self.assertTrue((session.directory / "exg" / "samples.csv").exists())

    async def test_lossless_writer_queue_overflow_is_explicit(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory, writer_queue_capacity=1)
            await manager.start(READY)
            manager.record_batch(batch())

            with self.assertRaises(SessionOverflow):
                manager.record_batch(batch())

            self.assertEqual(manager.state, "failed")
            await manager.interrupt(
                "writer overflow",
                clock_fit=clock_fit(),
                epoch_anchor=(1_000_000_000, 5_000_000),
            )

    async def test_writer_failure_interrupts_instead_of_hanging_or_completing(self):
        with tempfile.TemporaryDirectory() as directory:
            manager = SessionManager(directory)
            session = await manager.start(READY)
            manager._raw_writer = FailingWriter()

            manager.record_batch(batch())
            await asyncio.sleep(0)

            self.assertEqual(manager.state, "failed")
            completed = await asyncio.wait_for(
                manager.stop(
                    clock_fit=clock_fit(),
                    epoch_anchor=(1_000_000_000, 5_000_000),
                ),
                timeout=1,
            )
            state = json.loads((session.directory / "session.json").read_text())
            self.assertIs(completed, session)
            self.assertEqual(state["state"], "interrupted")
            self.assertIn("disk full", state["failure_reason"])


def clock_fit() -> ClockFit:
    return ClockFit(
        ns_per_tick=10_000,
        tick_origin=1_000,
        pc_origin_ns=5_000_000,
        accepted_count=8,
    )


if __name__ == "__main__":
    unittest.main()
