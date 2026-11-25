from __future__ import annotations

import asyncio
import csv
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import numpy as np

from emg_receiver.core.models import ExgBatch, IndexedExgBatch
from emg_receiver.plugins.base import PluginContext
from emg_receiver.plugins.builtin.baseline.streaming import BaselineClassifier
from emg_receiver.plugins.manager import PluginManager
from emg_receiver.review import ReviewService
from emg_receiver.runtime.event_bus import EventBus


class BaselineClassifierTests(unittest.TestCase):
    def test_requires_ch2_above_point_one_five_and_ch3_above_point_two_five_mv(self):
        for ch2_mv, ch3_mv, state in (
            (0.3, 0.3, "STANDING"),
            (0.2, 0.3, "STANDING"),
            (0.1501, 0.2501, "STANDING"),
            (0.3, 0.1, "SITTING"),
            (0.1, 0.3, "SITTING"),
            (0.15, 0.3, "SITTING"),
            (0.3, 0.25, "SITTING"),
            (0.15, 0.25, "SITTING"),
            (0.1499, 0.3, "SITTING"),
            (0.3, 0.2499, "SITTING"),
            (0.2, 0.2, "SITTING"),
            (0.0, 0.0, "SITTING"),
        ):
            with self.subTest(ch2_mv=ch2_mv, ch3_mv=ch3_mv):
                classifier = BaselineClassifier()
                for _ in range(24):
                    self.assertIsNone(classifier.push_sample(ch2_mv / 1000, ch3_mv / 1000))
                result = classifier.push_sample(ch2_mv / 1000, ch3_mv / 1000)
                self.assertEqual(result["state"], state)
                self.assertAlmostEqual(result["ch2_rms_mv"], ch2_mv)
                self.assertAlmostEqual(result["ch3_rms_mv"], ch3_mv)

    def test_uses_trailing_rms_and_changes_state_without_cooldown(self):
        classifier = BaselineClassifier()
        for index in range(25):
            value = 0.005 if index % 2 else -0.005
            result = classifier.push_sample(value, value)
        self.assertEqual(result["state"], "STANDING")
        for _ in range(25):
            result = classifier.push_sample(0.0, 0.0)
        self.assertEqual(result["state"], "SITTING")
        self.assertEqual(result["ch2_rms_mv"], 0.0)
        self.assertEqual(result["ch3_rms_mv"], 0.0)


def indexed_batch(channels, *, first_sample=0, first_counter=1, received_perf_ns=0):
    count = channels.shape[1]
    return IndexedExgBatch(
        first_sample,
        ExgBatch(
            sensor_ticks=np.arange(first_sample, first_sample + count),
            counters=(np.arange(first_counter - 1, first_counter - 1 + count) % 250) + 1,
            channels=channels,
            received_perf_ns=received_perf_ns,
        ),
        first_timestamp_ns=1_000_000_000 + first_sample * 4_000_000,
    )


class BaselinePluginTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.bus = EventBus()
        root = Path(__file__).resolve().parents[2] / "src/emg_receiver/plugins/builtin"
        self.manager = PluginManager(root, self.bus)
        self.manager.discover()

    async def test_live_bursts_match_review_across_counter_wrap_and_gap(self):
        sample_indices = np.r_[0:260, 273:533]
        time_s = sample_indices / 250
        active = (sample_indices >= 100) & (sample_indices < 350)
        signal = active * 0.0006 * np.sin(2 * np.pi * 20 * time_s)
        channels = np.zeros((4, len(sample_indices)))
        channels[1] = 0.020 + signal
        channels[2] = -0.011 + signal * 0.8
        counters = sample_indices % 250 + 1
        start_ns = 1_000_000_000

        with tempfile.TemporaryDirectory() as directory:
            session = Path(directory) / "baseline"
            (session / "exg").mkdir(parents=True)
            (session / "camera").mkdir()
            (session / "camera" / "video.mp4").write_bytes(b"video")
            (session / "session.json").write_text(json.dumps({
                "state": "completed", "started_epoch_ns": start_ns,
            }), encoding="utf-8")
            with (session / "exg" / "samples.csv").open("w", newline="", encoding="utf-8") as output:
                writer = csv.writer(output)
                writer.writerow(("timestamp_ns", "sensor_tick", "counter", "CH1", "CH2", "CH3", "CH4"))
                for index, sample_index in enumerate(sample_indices):
                    writer.writerow((
                        start_ns + int(sample_index) * 4_000_000,
                        int(sample_index), int(counters[index]), *channels[:, index],
                    ))
            expected = ReviewService(directory).load_baseline("baseline")

        self.assertEqual(len(expected), 472)
        self.assertEqual({row["state"] for row in expected}, {"SITTING", "STANDING"})
        results = self.bus.subscribe("plugin.result.baseline", capacity=None)
        await self.manager.enable("baseline")
        try:
            for start in range(0, len(sample_indices), 13):
                stop = start + 13
                self.bus.publish("waveform.exg", IndexedExgBatch(
                    start,
                    ExgBatch(
                        sensor_ticks=sample_indices[start:stop],
                        counters=counters[start:stop],
                        channels=channels[:, start:stop],
                        received_perf_ns=0,
                    ),
                    first_timestamp_ns=start_ns + int(sample_indices[start]) * 4_000_000,
                ))
            await asyncio.sleep(0)
            actual = []
            while True:
                try:
                    actual.append(results.get_nowait())
                except asyncio.QueueEmpty:
                    break
            self.assertEqual(len(actual), len(expected))
            for key in ("timestamp_ns", "sensor_tick", "state"):
                self.assertEqual([row[key] for row in actual], [row[key] for row in expected])
            np.testing.assert_allclose(
                [[row["ch2_rms_mv"], row["ch3_rms_mv"]] for row in actual],
                [[row["ch2_rms_mv"], row["ch3_rms_mv"]] for row in expected],
                rtol=1e-12, atol=1e-12,
            )
        finally:
            await self.manager.disable("baseline")
            results.close()

    async def test_discovered_module_filters_records_and_stops(self):
        self.assertIn("baseline", {status.manifest.id for status in self.manager.statuses()})
        manifest = self.manager.status("baseline").manifest
        self.assertEqual(manifest.dependencies, ())
        self.assertTrue(manifest.supports_recording)
        self.assertTrue(self.manager.frontend_path("baseline").is_file())
        results = self.bus.subscribe("plugin.result.baseline", capacity=None)
        await self.manager.enable("baseline")
        try:
            participants = self.manager.running_recording_plugins()
            plugin = next(instance for item, instance in participants if item.id == "baseline")
            with tempfile.TemporaryDirectory() as directory:
                session = SimpleNamespace(
                    directory=Path(directory), recording_started_perf_ns=0,
                    recording_stopped_perf_ns=None,
                )
                await plugin.on_session_start(session)
                time_s = np.arange(500) / 250
                channels = np.zeros((4, 500))
                channels[1:3] = 0.005 * np.sin(2 * np.pi * 20 * time_s)
                self.bus.publish("waveform.exg", indexed_batch(channels))
                first = await asyncio.wait_for(results.get(), timeout=1)
                self.assertEqual(first["timestamp_ns"], 1_096_000_000)
                last = first
                for _ in range(475):
                    last = results.get_nowait()
                self.assertEqual(last["state"], "STANDING")
                self.assertAlmostEqual(last["ch2_rms_mv"], 3.5355, places=3)
                self.assertAlmostEqual(last["ch3_rms_mv"], 3.5355, places=3)
                await plugin.on_session_stop(session)
                output = Path(directory) / "plugins/baseline/predictions.csv"
                with output.open(newline="", encoding="utf-8") as source:
                    rows = list(csv.DictReader(source))
                self.assertEqual(len(rows), 476)
                self.assertEqual(rows[-1]["state"], "STANDING")
                self.assertEqual(int(rows[-1]["timestamp_ns"]), last["timestamp_ns"])
                self.assertEqual(float(rows[-1]["ch2_rms_mv"]), last["ch2_rms_mv"])
        finally:
            await self.manager.disable("baseline")
            results.close()
        self.assertFalse(self.bus.has_subscribers("waveform.exg"))

    async def test_four_to_forty_hz_rejects_dc_and_out_of_band_signal(self):
        from emg_receiver.plugins.builtin.baseline.plugin import BaselinePlugin

        for frequency in (1, 80):
            with self.subTest(frequency=frequency):
                plugin = BaselinePlugin()
                await plugin.start(PluginContext("baseline", self.bus))
                try:
                    time_s = np.arange(1500) / 250
                    channels = np.full((4, 1500), 0.01)
                    channels[1:3] += 0.0005 * np.sin(2 * np.pi * frequency * time_s)
                    result = plugin.process_batch(indexed_batch(channels))[-1]
                    self.assertEqual(result["state"], "SITTING")
                    self.assertLess(result["ch2_rms_mv"], 0.05)
                finally:
                    await plugin.stop()

    async def test_fragmented_batches_keep_the_same_filter_rms_and_timestamps(self):
        from emg_receiver.plugins.builtin.baseline.plugin import BaselinePlugin

        plugins = [BaselinePlugin(), BaselinePlugin()]
        for plugin in plugins:
            await plugin.start(PluginContext("baseline", self.bus))
        try:
            time_s = np.arange(350) / 250
            channels = np.zeros((4, 350))
            channels[1] = 0.0005 * np.sin(2 * np.pi * 20 * time_s)
            channels[2] = 0.0003 * np.sin(2 * np.pi * 10 * time_s)
            whole = plugins[0].process_batch(indexed_batch(channels))
            fragmented = []
            for start, end in ((0, 10), (10, 24), (24, 27), (27, 200), (200, 350)):
                fragmented.extend(plugins[1].process_batch(indexed_batch(
                    channels[:, start:end], first_sample=start, first_counter=start + 1,
                )))
            self.assertEqual([row["timestamp_ns"] for row in fragmented], [row["timestamp_ns"] for row in whole])
            self.assertEqual([row["state"] for row in fragmented], [row["state"] for row in whole])
            np.testing.assert_allclose(
                [row["ch2_rms_mv"] for row in fragmented],
                [row["ch2_rms_mv"] for row in whole], rtol=1e-12,
            )
        finally:
            for plugin in plugins:
                await plugin.stop()

    async def test_one_active_channel_is_sitting_even_when_other_channels_are_active(self):
        from emg_receiver.plugins.builtin.baseline.plugin import BaselinePlugin

        for ch2_mv, ch3_mv in ((5.0, 0.1), (0.1, 5.0)):
            with self.subTest(ch2_mv=ch2_mv, ch3_mv=ch3_mv):
                plugin = BaselinePlugin()
                await plugin.start(PluginContext("baseline", self.bus))
                try:
                    signal = np.sin(2 * np.pi * 20 * np.arange(500) / 250)
                    channels = np.asarray([signal * amplitude / 1000 for amplitude in (1.0, ch2_mv, ch3_mv, 1.0)])
                    result = plugin.process_batch(indexed_batch(channels))[-1]
                    self.assertEqual(result["state"], "SITTING")
                    self.assertAlmostEqual(result["ch2_rms_mv"], ch2_mv / np.sqrt(2), places=3)
                    self.assertAlmostEqual(result["ch3_rms_mv"], ch3_mv / np.sqrt(2), places=3)
                finally:
                    await plugin.stop()

    async def test_batch_gap_restarts_filter_and_waits_for_a_complete_rms_window(self):
        from emg_receiver.plugins.builtin.baseline.plugin import BaselinePlugin

        plugin = BaselinePlugin()
        await plugin.start(PluginContext("baseline", self.bus))
        try:
            channels = np.zeros((4, 50))
            channels[1:3] = 0.0005 * np.sin(2 * np.pi * 20 * np.arange(50) / 250)
            self.assertTrue(plugin.process_batch(indexed_batch(channels)))
            self.assertEqual(plugin.process_batch(indexed_batch(
                channels[:, :24], first_sample=100, first_counter=101,
            )), [])
            results = plugin.process_batch(indexed_batch(
                channels[:, 24:25], first_sample=124, first_counter=125,
            ))
            self.assertEqual(len(results), 1)
            self.assertEqual(results[0]["timestamp_ns"], 1_496_000_000)
        finally:
            await plugin.stop()

    async def test_csv_respects_recording_boundaries_while_live_results_continue(self):
        from emg_receiver.plugins.builtin.baseline.plugin import BaselinePlugin

        plugin = BaselinePlugin()
        await plugin.start(PluginContext("baseline", self.bus))
        try:
            with tempfile.TemporaryDirectory() as directory:
                session = SimpleNamespace(
                    directory=Path(directory), recording_started_perf_ns=None,
                    recording_stopped_perf_ns=None,
                )
                await plugin.on_session_start(session)
                channels = np.zeros((4, 25))
                self.assertTrue(plugin.process_batch(indexed_batch(channels, received_perf_ns=50)))
                session.recording_started_perf_ns = 100
                for first_sample, received_perf_ns in ((25, 90), (50, 100)):
                    self.assertEqual(len(plugin.process_batch(indexed_batch(
                        channels, first_sample=first_sample, first_counter=first_sample + 1,
                        received_perf_ns=received_perf_ns,
                    ))), 25)
                session.recording_stopped_perf_ns = 200
                for first_sample, received_perf_ns in ((75, 201), (100, 199)):
                    self.assertEqual(len(plugin.process_batch(indexed_batch(
                        channels, first_sample=first_sample, first_counter=first_sample + 1,
                        received_perf_ns=received_perf_ns,
                    ))), 25)
                await plugin.on_session_stop(session)
                output = Path(directory) / "plugins/baseline/predictions.csv"
                with output.open(newline="", encoding="utf-8") as source:
                    rows = list(csv.DictReader(source))
                self.assertEqual(len(rows), 50)
                self.assertEqual([int(row["sensor_tick"]) for row in rows], list(range(50, 75)) + list(range(100, 125)))
        finally:
            await plugin.stop()
