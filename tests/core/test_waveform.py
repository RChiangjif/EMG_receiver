import unittest

import numpy as np

from emg_receiver.core.models import AccBatch, ExgBatch
from emg_receiver.core.waveform import WaveformService


def batch(values: list[float], first_tick: int) -> ExgBatch:
    count = len(values)
    channels = np.vstack(
        [np.asarray(values, dtype=float), np.zeros((3, count), dtype=float)]
    )
    return ExgBatch(
        sensor_ticks=np.arange(first_tick, first_tick + count, dtype=np.uint64),
        counters=np.arange(1, count + 1, dtype=np.uint8),
        channels=channels,
        received_perf_ns=first_tick,
    )


class WaveformServiceTests(unittest.TestCase):
    def test_metadata_contains_absolute_markers_but_no_sample_arrays(self):
        waveform = WaveformService(
            sample_rate=2,
            window_seconds=2,
            channel_indices=(0, 2),
            apply_filter=False,
        )
        waveform.append(batch([1.0, 2.0, 3.0, 4.0], 10))
        waveform.add_marker("start")

        metadata = waveform.metadata()

        self.assertEqual(metadata["enabled_channels"], [0, 2])
        self.assertEqual(metadata["markers"][-1], {"kind": "start", "sample_index": 3})
        self.assertEqual(metadata["acceleration"], {
            "available": False,
            "received_samples": 0,
        })
        self.assertNotIn("time_s", metadata)
        self.assertNotIn("channels", metadata)

    def test_append_returns_absolute_indices_independent_of_rolling_window(self):
        waveform = WaveformService(
            sample_rate=2,
            window_seconds=1,
            channel_indices=(0,),
            apply_filter=False,
        )

        self.assertEqual(waveform.append(batch([1.0, 2.0], 10)), 0)
        self.assertEqual(waveform.append(batch([3.0, 4.0, 5.0], 12)), 2)
        self.assertEqual(
            waveform.append_acc(AccBatch(
                axes=np.array([[1, 2], [3, 4], [5, 6]], dtype=np.int16),
                received_perf_ns=20,
            )),
            0,
        )
        self.assertEqual(
            waveform.append_acc(AccBatch(
                axes=np.array([[7], [8], [9]], dtype=np.int16),
                received_perf_ns=21,
            )),
            2,
        )

        waveform.reset()

        self.assertEqual(waveform.append(batch([6.0], 30)), 0)
        self.assertEqual(
            waveform.append_acc(AccBatch(
                axes=np.array([[10], [11], [12]], dtype=np.int16),
                received_perf_ns=31,
            )),
            0,
        )

    def test_display_filter_range_can_change_without_replacing_samples(self):
        sample_rate = 250
        time_s = np.arange(sample_rate, dtype=float) / sample_rate
        five_hz = np.sin(2 * np.pi * 5 * time_s)
        fifty_hz = np.sin(2 * np.pi * 50 * time_s)
        values = five_hz + fifty_hz
        waveform = WaveformService(
            sample_rate=sample_rate,
            window_seconds=1,
            channel_indices=(0,),
        )
        waveform.append(ExgBatch(
            sensor_ticks=np.arange(sample_rate, dtype=np.uint64),
            counters=(np.arange(sample_rate) % 250 + 1).astype(np.uint8),
            channels=np.vstack([values, np.zeros((3, sample_rate))]),
            received_perf_ns=10,
        ))

        low_band = np.asarray(waveform.snapshot()["channels"]["CH1"])
        waveform.set_filter_range(20, 100)
        high_band = np.asarray(waveform.snapshot()["channels"]["CH1"])

        self.assertGreater(abs(low_band @ five_hz), 5 * abs(low_band @ fifty_hz))
        self.assertGreater(abs(high_band @ fifty_hz), 5 * abs(high_band @ five_hz))
        self.assertEqual(waveform.filter_low_hz, 20.0)
        self.assertEqual(waveform.filter_high_hz, 100.0)

    def test_display_filter_rejects_invalid_or_unrepresentable_ranges(self):
        waveform = WaveformService()

        for low_hz, high_hz in ((0, 40), (40, 40), (50, 20), (20, 125)):
            with self.subTest(low_hz=low_hz, high_hz=high_hz):
                with self.assertRaisesRegex(ValueError, "display filter"):
                    waveform.set_filter_range(low_hz, high_hz)

    def test_accelerometer_uses_independent_50_hz_rolling_window(self):
        waveform = WaveformService(window_seconds=1, apply_filter=False)
        waveform.append_acc(AccBatch(
            axes=np.array([[1, 2, 3], [11, 12, 13], [21, 22, 23]]),
            received_perf_ns=10,
        ))

        snapshot = waveform.snapshot()["acceleration"]

        self.assertTrue(snapshot["available"])
        self.assertEqual(snapshot["received_samples"], 3)
        self.assertEqual(snapshot["time_s"], [-0.04, -0.02, 0.0])
        self.assertEqual(snapshot["axes"]["X"], [1, 2, 3])
        self.assertEqual(snapshot["axes"]["Y"], [11, 12, 13])
        self.assertEqual(snapshot["axes"]["Z"], [21, 22, 23])

    def test_disabling_one_channel_preserves_the_other_channel_buffers(self):
        waveform = WaveformService(
            sample_rate=4,
            window_seconds=1,
            channel_indices=(0, 1, 2, 3),
            apply_filter=False,
        )
        waveform.append(ExgBatch(
            sensor_ticks=np.arange(10, 14, dtype=np.uint64),
            counters=np.arange(1, 5, dtype=np.uint8),
            channels=np.array([
                [1.0, 2.0, 3.0, 4.0],
                [11.0, 12.0, 13.0, 14.0],
                [21.0, 22.0, 23.0, 24.0],
                [31.0, 32.0, 33.0, 34.0],
            ]),
            received_perf_ns=10,
        ))

        waveform.set_channel_indices((0, 1, 2))
        snapshot = waveform.snapshot()

        self.assertEqual(snapshot["channels"]["CH1"], [1.0, 2.0, 3.0, 4.0])
        self.assertEqual(snapshot["channels"]["CH2"], [11.0, 12.0, 13.0, 14.0])
        self.assertEqual(snapshot["channels"]["CH3"], [21.0, 22.0, 23.0, 24.0])
        self.assertEqual(snapshot["channels"]["CH4"], [])

        waveform.append(ExgBatch(
            sensor_ticks=np.array([14], dtype=np.uint64),
            counters=np.array([5], dtype=np.uint8),
            channels=np.array([[5.0], [15.0], [25.0], [35.0]]),
            received_perf_ns=14,
        ))
        waveform.set_channel_indices((0, 1, 2, 3))

        self.assertEqual(waveform.snapshot()["channels"]["CH4"], [32.0, 33.0, 34.0, 35.0])

    def test_reports_channels_stuck_at_adc_full_scale(self):
        waveform = WaveformService(
            sample_rate=4,
            window_seconds=1,
            channel_indices=(0, 1),
            apply_filter=False,
        )
        waveform.append(ExgBatch(
            sensor_ticks=np.arange(10, 14, dtype=np.uint64),
            counters=np.arange(1, 5, dtype=np.uint8),
            channels=np.array([
                [-0.1875, -0.1875, -0.1875, -0.1875],
                [0.0, 0.0001, -0.0001, 0.0],
                [0.0, 0.0, 0.0, 0.0],
                [0.0, 0.0, 0.0, 0.0],
            ]),
            received_perf_ns=10,
        ))

        self.assertEqual(waveform.snapshot()["saturated_channels"], ["CH1"])

    def test_all_four_slots_remain_present_and_disabled_channels_stay_empty(self):
        waveform = WaveformService(
            sample_rate=4,
            window_seconds=1,
            channel_indices=(0,),
            apply_filter=False,
        )
        first = batch([1.0, 2.0], 10)
        waveform.append(first)

        snapshot = waveform.snapshot()
        self.assertEqual(list(snapshot["channels"]), ["CH1", "CH2", "CH3", "CH4"])
        self.assertEqual(snapshot["channels"]["CH1"], [1.0, 2.0])
        self.assertEqual(snapshot["channels"]["CH2"], [])

        waveform.set_channel_indices((1, 3))
        second = ExgBatch(
            sensor_ticks=np.array([12, 13], dtype=np.uint64),
            counters=np.array([3, 4], dtype=np.uint8),
            channels=np.array([
                [3.0, 4.0],
                [13.0, 14.0],
                [23.0, 24.0],
                [33.0, 34.0],
            ]),
            received_perf_ns=12,
        )
        waveform.append(second)

        snapshot = waveform.snapshot()
        self.assertEqual(snapshot["channels"]["CH1"], [])
        self.assertEqual(snapshot["channels"]["CH2"], [0.0, 0.0, 13.0, 14.0])
        self.assertEqual(snapshot["channels"]["CH3"], [])
        self.assertEqual(snapshot["channels"]["CH4"], [0.0, 0.0, 33.0, 34.0])

    def test_all_channels_can_be_disabled(self):
        waveform = WaveformService(channel_indices=(), apply_filter=False)
        waveform.append(batch([1.0, 2.0], 10))

        self.assertEqual(
            waveform.snapshot()["channels"],
            {"CH1": [], "CH2": [], "CH3": [], "CH4": []},
        )

    def test_rolling_snapshot_keeps_one_window_and_marks_warmup_ready(self):
        waveform = WaveformService(
            sample_rate=4,
            window_seconds=1,
            channel_indices=(0,),
            apply_filter=False,
        )
        waveform.append(batch([1.0, 2.0], 10))
        self.assertFalse(waveform.ready)

        waveform.append(batch([3.0, 4.0, 5.0], 12))
        snapshot = waveform.snapshot()

        self.assertTrue(snapshot["ready"])
        self.assertEqual(snapshot["received_samples"], 5)
        self.assertEqual(snapshot["time_s"], [-0.75, -0.5, -0.25, 0.0])
        self.assertEqual(snapshot["channels"]["CH1"], [2.0, 3.0, 4.0, 5.0])

    def test_snapshot_downsamples_without_changing_latest_point(self):
        waveform = WaveformService(
            sample_rate=8,
            window_seconds=1,
            channel_indices=(0,),
            apply_filter=False,
        )
        waveform.append(batch(list(range(8)), 20))

        snapshot = waveform.snapshot(max_points=4)

        self.assertEqual(snapshot["channels"]["CH1"], [0.0, 2.0, 4.0, 7.0])
        self.assertEqual(snapshot["time_s"][-1], 0.0)

    def test_calibration_marker_tracks_warmup_boundary_until_it_leaves_window(self):
        waveform = WaveformService(
            sample_rate=4,
            window_seconds=1,
            channel_indices=(0,),
            apply_filter=False,
        )

        waveform.append(batch([1.0, 2.0], 10))
        waveform.append(batch([3.0, 4.0, 5.0], 12))

        self.assertEqual(
            waveform.snapshot()["markers"],
            [{"kind": "calibrated", "time_s": -0.25}],
        )

        waveform.append(batch([6.0, 7.0, 8.0, 9.0], 15))

        self.assertEqual(waveform.snapshot()["markers"], [])

    def test_recording_markers_move_with_the_rolling_window(self):
        waveform = WaveformService(
            sample_rate=4,
            window_seconds=1,
            channel_indices=(0,),
            apply_filter=False,
        )
        waveform.append(batch([1.0, 2.0, 3.0, 4.0, 5.0], 10))
        waveform.add_marker("start")
        waveform.append(batch([6.0, 7.0], 15))
        waveform.add_marker("stop")

        self.assertEqual(
            waveform.snapshot()["markers"],
            [
                {"kind": "calibrated", "time_s": -0.75},
                {"kind": "start", "time_s": -0.5},
                {"kind": "stop", "time_s": 0.0},
            ],
        )

        waveform.append(batch([8.0, 9.0, 10.0], 17))

        self.assertEqual(
            waveform.snapshot()["markers"],
            [{"kind": "stop", "time_s": -0.75}],
        )

        waveform.append(batch([11.0], 20))

        self.assertEqual(waveform.snapshot()["markers"], [])

    def test_reset_requires_a_fresh_warmup_after_reconnect(self):
        waveform = WaveformService(
            sample_rate=2,
            window_seconds=2,
            channel_indices=(0,),
            apply_filter=False,
        )
        waveform.append(batch([1.0, 2.0, 3.0, 4.0], 10))
        waveform.add_marker("start")
        self.assertTrue(waveform.ready)

        waveform.reset()

        snapshot = waveform.snapshot()
        self.assertFalse(waveform.ready)
        self.assertEqual(snapshot["received_samples"], 0)
        self.assertEqual(snapshot["channels"]["CH1"], [])
        self.assertEqual(snapshot["markers"], [])
        self.assertFalse(snapshot["acceleration"]["available"])


if __name__ == "__main__":
    unittest.main()
