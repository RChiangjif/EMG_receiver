"""PC-side clock alignment for the TS01 / SY01 / SR01 receiver protocol.

The nominal tick rate was verified on EXG_34DA4082; it must be checked again
if the firmware changes. The supplied older firmware lacks these messages.
"""

from dataclasses import dataclass
from math import ceil, isfinite

import yaml


TICK_BITS = 24
TICK_MODULUS = 1 << TICK_BITS
HALF_WRAP = TICK_MODULUS // 2
NOMINAL_TICK_HZ = 32768
NOMINAL_NS_PER_TICK = 1_000_000_000 / NOMINAL_TICK_HZ


class AmbiguousTickGap(ValueError):
    """The 24-bit counter cannot be placed in a unique clock epoch."""


class NoSyncObservations(ValueError):
    """No usable clock exchanges were available for fitting."""


class TickUnwrapper:
    """Expand 24-bit RTC ticks while rejecting gaps that permit an extra wrap."""

    def __init__(self, tick_hz=NOMINAL_TICK_HZ):
        if isinstance(tick_hz, bool) or not isinstance(tick_hz, (int, float)) or not isfinite(tick_hz) or tick_hz <= 0:
            raise ValueError("Sensor tick rate must be a positive finite number")
        self.tick_hz = tick_hz
        self.latest = None
        self.latest_host_ns = None

    def project(self, raw_tick, host_ns):
        if not isinstance(raw_tick, int) or not 0 <= raw_tick < TICK_MODULUS:
            raise ValueError("Sensor tick must be a 24-bit unsigned integer")
        if self.latest is None:
            self.latest = raw_tick
            self.latest_host_ns = host_ns
            return raw_tick

        elapsed_ns = host_ns - self.latest_host_ns
        if elapsed_ns < 0:
            raise AmbiguousTickGap("PC monotonic clock moved backwards")
        if elapsed_ns >= HALF_WRAP * 1_000_000_000 / self.tick_hz:
            raise AmbiguousTickGap("No RTC observation for at least half a wrap")

        wrapped_distance = (raw_tick - self.latest + HALF_WRAP) % TICK_MODULUS - HALF_WRAP
        if wrapped_distance == -HALF_WRAP:
            raise AmbiguousTickGap("Sensor tick is exactly half a wrap away")
        expected_distance = elapsed_ns * self.tick_hz / 1_000_000_000
        if abs(wrapped_distance - expected_distance) > max(2 * self.tick_hz, expected_distance * 0.1):
            raise AmbiguousTickGap("Sensor tick change disagrees with elapsed PC time")
        candidate = self.latest + wrapped_distance
        if candidate < 0:
            raise AmbiguousTickGap("Sensor tick predates the known RTC epoch")
        if candidate > self.latest:
            self.latest = candidate
            self.latest_host_ns = host_ns
        return candidate


def expand_packet_ticks(first_raw, last_raw, counters, unwrapper, host_ns):
    """Interpolate 13 sample ticks between the packet's first and last ticks."""
    if len(counters) != 13 or any(not 1 <= value <= 250 for value in counters):
        raise ValueError("Expected 13 valid EXG sample counters")
    if any(right != left % 250 + 1 for left, right in zip(counters, counters[1:])):
        raise ValueError("EXG sample counters are not consecutive")
    if not 0 <= first_raw < TICK_MODULUS or not 0 <= last_raw < TICK_MODULUS:
        raise ValueError("Packet ticks must be 24-bit unsigned integers")

    span = (last_raw - first_raw) % TICK_MODULUS
    if not 12 <= span < HALF_WRAP:
        raise AmbiguousTickGap("Packet tick span is zero, too short, or ambiguous")

    # On the first packet, the first tick can already be in the next epoch.
    # A crossing packet provides enough information to place that epoch.
    if unwrapper.latest is None and last_raw < first_raw:
        unwrapper.latest = first_raw
        unwrapper.latest_host_ns = host_ns
    first = unwrapper.project(first_raw, host_ns)
    last = first + span
    ticks = [first + (span * index + 6) // 12 for index in range(13)]
    if any(right <= left for left, right in zip(ticks, ticks[1:])):
        raise ValueError("Packet samples do not have increasing ticks")
    if last > unwrapper.latest:
        unwrapper.latest = last
        unwrapper.latest_host_ns = host_ns
    return ticks


@dataclass(frozen=True)
class SyncObservation:
    sync_id: int
    p1: int
    m2: int
    m3: int
    p4: int
    burst_id: int


@dataclass(frozen=True)
class ClockFit:
    ns_per_tick: float
    tick_origin: float
    pc_origin_ns: float
    accepted_count: int
    nominal_ns_per_tick: float = NOMINAL_NS_PER_TICK

    @property
    def skew_ppm(self):
        return (self.ns_per_tick / self.nominal_ns_per_tick - 1) * 1_000_000

    def pc_ns(self, tick):
        return round(self.pc_origin_ns + (tick - self.tick_origin) * self.ns_per_tick)


def fit_clock(observations, lowest_rtt_fraction, tick_hz=NOMINAL_TICK_HZ):
    """Fit sensor ticks to PC monotonic ns using low latency NTP exchanges."""
    if not 0 < lowest_rtt_fraction <= 1:
        raise ValueError("lowest_rtt_fraction must be in (0, 1]")
    if isinstance(tick_hz, bool) or not isinstance(tick_hz, (int, float)) or not isfinite(tick_hz) or tick_hz <= 0:
        raise ValueError("Sensor tick rate must be a positive finite number")
    nominal_ns_per_tick = 1_000_000_000 / tick_hz

    bursts = {}
    for obs in observations:
        if obs.p4 <= obs.p1 or obs.m3 < obs.m2:
            continue
        device_elapsed_ns = (obs.m3 - obs.m2) * nominal_ns_per_tick
        rtt_ns = (obs.p4 - obs.p1) - device_elapsed_ns
        if rtt_ns < 0:
            continue
        sensor_midpoint = (obs.m2 + obs.m3) / 2
        pc_midpoint = (obs.p1 + obs.p4) / 2
        bursts.setdefault(obs.burst_id, []).append((rtt_ns, sensor_midpoint, pc_midpoint))

    accepted = []
    for samples in bursts.values():
        samples.sort(key=lambda item: item[0])
        accepted.extend(samples[:max(1, ceil(len(samples) * lowest_rtt_fraction))])
    if not accepted:
        raise NoSyncObservations("No valid SY01/SR01 clock exchanges")

    tick_origin = sum(item[1] for item in accepted) / len(accepted)
    pc_origin_ns = sum(item[2] for item in accepted) / len(accepted)
    numerator = sum((tick - tick_origin) * (pc - pc_origin_ns)
                    for _, tick, pc in accepted)
    denominator = sum((tick - tick_origin) ** 2 for _, tick, _ in accepted)
    ns_per_tick = numerator / denominator if denominator else nominal_ns_per_tick
    # A short initial burst cannot estimate crystal drift reliably. Use the
    # nominal rate until the observations cover a useful time interval.
    tick_span = max(item[1] for item in accepted) - min(item[1] for item in accepted)
    if tick_span < tick_hz * 30:
        ns_per_tick = nominal_ns_per_tick
    elif not isfinite(ns_per_tick) or ns_per_tick <= 0:
        raise NoSyncObservations("Clock observations do not produce an increasing time model")
    return ClockFit(ns_per_tick, tick_origin, pc_origin_ns, len(accepted), nominal_ns_per_tick)


def anchor_epoch_ns(epoch_ns, perf_counter_ns, target_perf_ns):
    """Convert a monotonic PC timestamp using a nearby Unix epoch anchor."""
    return epoch_ns + target_perf_ns - perf_counter_ns


@dataclass(frozen=True)
class SyncConfig:
    sensor_tick_hz: int
    initial_exchanges: int
    exchange_interval_ms: int
    minimum_initial_accepted: int
    background_interval_s: float
    background_exchanges: int
    final_exchanges: int
    response_timeout_ms: int
    lowest_rtt_fraction: float


def load_sync_config(path):
    with open(path, encoding="utf-8") as config_file:
        values = yaml.safe_load(config_file)
    if not isinstance(values, dict):
        raise ValueError("Synchronization config must be a YAML mapping")
    integer_fields = ("sensor_tick_hz", "initial_exchanges", "exchange_interval_ms",
                      "minimum_initial_accepted", "background_exchanges",
                      "final_exchanges", "response_timeout_ms")
    for name in integer_fields:
        value = values.get(name)
        if type(value) is not int or value <= 0:
            raise ValueError(f"{name} must be a positive integer")
    for name in ("background_interval_s", "lowest_rtt_fraction"):
        value = values.get(name)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not isfinite(value) or value <= 0:
            raise ValueError(f"{name} must be a positive finite number")
    if values["lowest_rtt_fraction"] > 1:
        raise ValueError("lowest_rtt_fraction must not exceed 1")
    if values["minimum_initial_accepted"] > values["initial_exchanges"]:
        raise ValueError("minimum_initial_accepted exceeds initial_exchanges")
    return SyncConfig(**{name: values[name] for name in SyncConfig.__dataclass_fields__})
