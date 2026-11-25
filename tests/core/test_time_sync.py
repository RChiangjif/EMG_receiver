import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from emg_receiver.core.time_sync import (
    AmbiguousTickGap,
    ArrivalFloor,
    ClockFit,
    NoSyncObservations,
    PacketClockEstimator,
    SampleCounterClock,
    SyncObservation,
    TickUnwrapper,
    anchor_epoch_ns,
    expand_packet_ticks,
    fit_clock,
    load_sync_config,
)


class TimeSyncTests(unittest.TestCase):
    def test_legacy_counter_clock_preserves_wrap_and_missing_samples(self):
        clock = SampleCounterClock(250)
        first = clock.expand([246, 247, 248, 249, 250, 1, 2, 3, 4, 5, 6, 7, 8], 1_048_000_000)
        following = clock.expand(list(range(22, 35)), 1_152_000_000)
        self.assertEqual(first, list(range(13)))
        self.assertEqual(following, list(range(26, 39)))
        fit = clock.fit()
        self.assertEqual(fit.source, "host_sample_counter")
        self.assertEqual(fit.ns_per_tick, 4_000_000)
        self.assertEqual(fit.pc_ns(0), 1_000_000_000)
        self.assertEqual(fit.pc_ns(26), 1_104_000_000)
        clock.reset()
        with self.assertRaises(NoSyncObservations):
            clock.fit()

    def test_legacy_counter_clock_uses_existing_arrival_fit_for_host_clock_skew(self):
        clock = SampleCounterClock(250)
        period_ns = 4_333_333
        for packet in range(800):
            indices = range(packet * 13, (packet + 1) * 13)
            counters = [index % 250 + 1 for index in indices]
            expanded = clock.expand(counters, 1_000_000_000 + indices[-1] * period_ns)
            self.assertEqual(expanded, list(indices))
        self.assertAlmostEqual(clock.fit().ns_per_tick, period_ns, places=5)

    def test_packet_crosses_24_bit_wrap(self):
        clock = TickUnwrapper()
        first = (1 << 24) - 800
        ticks = expand_packet_ticks(first, 773, tuple(range(1, 14)), clock, 100)
        self.assertEqual((ticks[0], ticks[-1]), (first, (1 << 24) + 773))
        self.assertTrue(all(a < b for a, b in zip(ticks, ticks[1:])))
        self.assertEqual(clock.project(900, 200), (1 << 24) + 900)

    def test_lost_epoch_and_invalid_packet_are_rejected(self):
        clock = TickUnwrapper()
        clock.project(10, 0)
        with self.assertRaises(AmbiguousTickGap):
            clock.project(20, 257_000_000_000)
        reset_clock = TickUnwrapper()
        reset_clock.project(100_000, 0)
        with self.assertRaises(AmbiguousTickGap):
            reset_clock.project(1_000, 1_000_000_000)
        with self.assertRaises(ValueError):
            expand_packet_ticks(100, 200, (1,) * 13, TickUnwrapper(), 0)
        with self.assertRaises(AmbiguousTickGap):
            expand_packet_ticks(
                100, 100 + (1 << 23), tuple(range(1, 14)), TickUnwrapper(), 0
            )

    def test_packet_interpolation_does_not_assume_250_hz(self):
        ticks = expand_packet_ticks(
            1_000, 2_638, tuple(range(1, 14)), TickUnwrapper(), 0
        )
        self.assertEqual((ticks[0], ticks[-1]), (1_000, 2_638))
        self.assertEqual(ticks[6] - ticks[0], 819)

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

    def test_arrival_floor_shifts_fit_to_fastest_recent_packet(self):
        fit = ClockFit(1_000_000.0, 0.0, 0.0, 1, 1_000_000.0)
        floor = ArrivalFloor(window_ns=10_000_000_000)
        # Ticks map 900 ms before arrival, plus 5-40 ms of transport.
        floor.add(1_000, 1_940_000_000)
        floor.add(2_000, 2_905_000_000)
        floor.add(3_000, 3_925_000_000)

        offset = floor.offset_ns(fit)

        self.assertEqual(offset, 905_000_000)
        self.assertEqual(replace(fit, arrival_offset_ns=offset).pc_ns(2_000), 2_905_000_000)

    def test_arrival_floor_forgets_old_packets_and_never_moves_samples_earlier(self):
        fit = ClockFit(1_000_000.0, 0.0, 0.0, 1, 1_000_000.0)
        floor = ArrivalFloor(window_ns=1_000_000_000)
        floor.add(1_000, 1_005_000_000)
        floor.add(3_000, 3_900_000_000)
        self.assertEqual(floor.offset_ns(fit), 900_000_000)

        floor.reset()
        self.assertEqual(floor.offset_ns(fit), 0)
        floor.add(1_000, 999_000_000)
        self.assertEqual(floor.offset_ns(fit), 0)

    def test_low_rtt_fit_and_epoch_anchor(self):
        base = 1_000_000_000_000
        observations = []
        for burst, seconds in enumerate((0, 120, 240)):
            for index, extra_latency in enumerate(
                (100_000, 20_000_000, 40_000_000, 60_000_000)
            ):
                tick = seconds * 32768 + index * 32768
                pc = base + tick * 30_518
                observations.append(
                    SyncObservation(
                        index, pc - 1_000_000, tick, tick,
                        pc + 1_000_000 + extra_latency, burst,
                    )
                )
        fit = fit_clock(observations, 0.25)
        self.assertEqual(fit.accepted_count, 3)
        self.assertAlmostEqual(fit.ns_per_tick, 30_518, delta=1)
        self.assertEqual(anchor_epoch_ns(5_000, 2_000, 2_100), 5_100)
        with self.assertRaises(NoSyncObservations):
            fit_clock([], 0.25)

    def test_configured_tick_rate_changes_wrap_limit_and_fit(self):
        clock = TickUnwrapper(1_000_000)
        clock.project(100, 0)
        with self.assertRaises(AmbiguousTickGap):
            clock.project(200, 9_000_000_000)
        observation = SyncObservation(
            1, 900_000_000, 1_000_000, 1_000_000, 1_100_000_000, 0
        )
        fit = fit_clock([observation], 1, 1_000_000)
        self.assertEqual(fit.pc_ns(1_000_001) - fit.pc_ns(1_000_000), 1_000)

    def test_fit_preserves_observed_pc_clock_rate(self):
        observations = []
        for burst, seconds in enumerate((0, 60, 120)):
            tick = seconds * 32768
            pc = 1_000_000_000_000 + round(seconds * 1_083_000_000)
            observations.append(
                SyncObservation(burst, pc - 1_000_000, tick, tick,
                                pc + 1_000_000, burst)
            )
        fit = fit_clock(observations, 1)
        self.assertAlmostEqual(fit.skew_ppm, 83_000, delta=1)
        self.assertEqual(fit.pc_ns(120 * 32768), 1_129_960_000_000)

    def test_packet_clock_fallback_uses_nominal_short_fit_and_observed_long_fit(self):
        short = PacketClockEstimator(1_000)
        short.add(1_000, 10_000_000_000)
        short.add(2_000, 11_010_000_000)
        short_fit = short.fit()
        self.assertEqual(short_fit.source, "packet_arrival")
        self.assertEqual(short_fit.ns_per_tick, 1_000_000)

        long = PacketClockEstimator(1_000)
        long.add(1_000, 10_000_000_000)
        long.add(41_000, 50_400_000_000)
        long_fit = long.fit()
        self.assertAlmostEqual(long_fit.ns_per_tick, 1_010_000)

    def test_config_validation(self):
        root = Path(__file__).resolve().parents[2]
        config = load_sync_config(root / "src/emg_receiver/config/sync.yaml")
        self.assertEqual(config.initial_exchanges, 24)
        with tempfile.TemporaryDirectory() as directory:
            bad = Path(directory) / "bad.yaml"
            bad.write_text("initial_exchanges: true\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                load_sync_config(bad)


if __name__ == "__main__":
    unittest.main()
