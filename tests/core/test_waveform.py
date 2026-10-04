import unittest

import numpy as np

from emg_receiver.core.models import ExgBatch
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


if __name__ == "__main__":
    unittest.main()
