import unittest

from emg_receiver.core.time_sync import SyncObservation, fit_clock


class ClockFitTests(unittest.TestCase):
    def test_low_rtt_fit_maps_ticks_to_host_clock(self):
        observations = [
            SyncObservation(
                sync_id=index,
                p1=1_000_000_000 + index * 1_000_000 - 10_000,
                m2=10_000 + index * 32,
                m3=10_000 + index * 32,
                p4=1_000_000_000 + index * 1_000_000 + 10_000,
                burst_id=0,
            )
            for index in range(8)
        ]

        fit = fit_clock(observations, lowest_rtt_fraction=1.0, tick_hz=32_000)

        self.assertEqual(fit.accepted_count, 8)
        self.assertAlmostEqual(fit.ns_per_tick, 31_250.0, places=3)
        self.assertAlmostEqual(fit.pc_ns(10_032), 1_001_000_000, delta=1)


if __name__ == "__main__":
    unittest.main()
