"""PC-side clock alignment for the TS01 / SY01 / SR01 protocol."""

from collections import deque
from dataclasses import dataclass, replace
from math import ceil, isfinite
from pathlib import Path

import yaml

from .protocol import EXG_COUNTER_MODULUS


TICK_BITS = 24
TICK_MODULUS = 1 << TICK_BITS
HALF_WRAP = TICK_MODULUS // 2
NOMINAL_TICK_HZ = 32768
NOMINAL_NS_PER_TICK = 1_000_000_000 / NOMINAL_TICK_HZ
HOST_SAMPLE_COUNTER = "host_sample_counter"


class AmbiguousTickGap(ValueError):
    pass


class NoSyncObservations(ValueError):
    pass


class TickUnwrapper:
    def __init__(self, tick_hz: float = NOMINAL_TICK_HZ):
        if isinstance(tick_hz, bool) or not isinstance(tick_hz, (int, float)) or not isfinite(tick_hz) or tick_hz <= 0:
            raise ValueError("Sensor tick rate must be a positive finite number")
        self.tick_hz = tick_hz
        self.latest: int | None = None
        self.latest_host_ns: int | None = None

    def project(
        self,
        raw_tick: int,
        host_ns: int,
        *,
        validate_host_time: bool = True,
    ) -> int:
        if not isinstance(raw_tick, int) or not 0 <= raw_tick < TICK_MODULUS:
            raise ValueError("Sensor tick must be a 24-bit unsigned integer")
        if self.latest is None:
            self.latest = raw_tick
            self.latest_host_ns = host_ns
            return raw_tick
        assert self.latest_host_ns is not None
        elapsed_ns = host_ns - self.latest_host_ns
        if elapsed_ns < 0:
            raise AmbiguousTickGap("PC monotonic clock moved backwards")
        if validate_host_time and elapsed_ns >= HALF_WRAP * 1_000_000_000 / self.tick_hz:
            raise AmbiguousTickGap("No RTC observation for at least half a wrap")
        wrapped_distance = (raw_tick - self.latest + HALF_WRAP) % TICK_MODULUS - HALF_WRAP
        if wrapped_distance == -HALF_WRAP:
            raise AmbiguousTickGap("Sensor tick is exactly half a wrap away")
        if validate_host_time:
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


def expand_packet_ticks(
    first_raw,
    last_raw,
    counters,
    unwrapper,
    host_ns,
    *,
    validate_host_time=True,
):
    if len(counters) != 13 or any(not 1 <= value <= 250 for value in counters):
        raise ValueError("Expected 13 valid EXG sample counters")
    if any(right != left % 250 + 1 for left, right in zip(counters, counters[1:])):
        raise ValueError("EXG sample counters are not consecutive")
    if not 0 <= first_raw < TICK_MODULUS or not 0 <= last_raw < TICK_MODULUS:
        raise ValueError("Packet ticks must be 24-bit unsigned integers")
    span = (last_raw - first_raw) % TICK_MODULUS
    if not 12 <= span < HALF_WRAP:
        raise AmbiguousTickGap("Packet tick span is zero, too short, or ambiguous")
    if unwrapper.latest is None and last_raw < first_raw:
        unwrapper.latest = first_raw
        unwrapper.latest_host_ns = host_ns
    first = unwrapper.project(
        first_raw,
        host_ns,
        validate_host_time=validate_host_time,
    )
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
    source: str = "sync"
    # Added to every mapped time; see ArrivalFloor.
    arrival_offset_ns: int = 0

    @property
    def skew_ppm(self) -> float:
        return (self.ns_per_tick / self.nominal_ns_per_tick - 1) * 1_000_000

    def pc_ns(self, tick: float) -> int:
        return (
            round(self.pc_origin_ns + (tick - self.tick_origin) * self.ns_per_tick)
            + self.arrival_offset_ns
        )


def fit_clock(observations, lowest_rtt_fraction, tick_hz=NOMINAL_TICK_HZ):
    if not 0 < lowest_rtt_fraction <= 1:
        raise ValueError("lowest_rtt_fraction must be in (0, 1]")
    if isinstance(tick_hz, bool) or not isinstance(tick_hz, (int, float)) or not isfinite(tick_hz) or tick_hz <= 0:
        raise ValueError("Sensor tick rate must be a positive finite number")
    nominal_ns_per_tick = 1_000_000_000 / tick_hz
    bursts = {}
    for observation in observations:
        if observation.p4 <= observation.p1 or observation.m3 < observation.m2:
            continue
        device_elapsed_ns = (observation.m3 - observation.m2) * nominal_ns_per_tick
        rtt_ns = (observation.p4 - observation.p1) - device_elapsed_ns
        if rtt_ns < 0:
            continue
        sensor_midpoint = (observation.m2 + observation.m3) / 2
        pc_midpoint = (observation.p1 + observation.p4) / 2
        bursts.setdefault(observation.burst_id, []).append((rtt_ns, sensor_midpoint, pc_midpoint))
    accepted = []
    for samples in bursts.values():
        samples.sort(key=lambda item: item[0])
        accepted.extend(samples[:max(1, ceil(len(samples) * lowest_rtt_fraction))])
    if not accepted:
        raise NoSyncObservations("No valid SY01/SR01 clock exchanges")
    tick_origin = sum(item[1] for item in accepted) / len(accepted)
    pc_origin_ns = sum(item[2] for item in accepted) / len(accepted)
    numerator = sum((tick - tick_origin) * (pc - pc_origin_ns) for _, tick, pc in accepted)
    denominator = sum((tick - tick_origin) ** 2 for _, tick, _ in accepted)
    ns_per_tick = numerator / denominator if denominator else nominal_ns_per_tick
    tick_span = max(item[1] for item in accepted) - min(item[1] for item in accepted)
    if tick_span < tick_hz * 30:
        ns_per_tick = nominal_ns_per_tick
    elif not isfinite(ns_per_tick) or ns_per_tick <= 0:
        raise NoSyncObservations("Clock observations do not produce an increasing time model")
    return ClockFit(ns_per_tick, tick_origin, pc_origin_ns, len(accepted), nominal_ns_per_tick)


class ArrivalFloor:
    """How far a tick-to-host clock maps samples earlier than they arrive.

    A sample cannot reach the host before it is taken, so the smallest
    (arrival - mapped time of the packet's newest sample) over recent packets
    is how early the mapped times run, plus the fastest packet's transport
    latency (a few ms). The EXG firmware's TS01 ticks run about 0.9 s early
    against its SY01/SR01 replies; shifting by this floor places the fastest
    recent packet at zero delay. With correct ticks the floor is just that
    transport latency, so the correction stays a few ms.
    """

    def __init__(self, window_ns: int = 10_000_000_000):
        if window_ns <= 0:
            raise ValueError("window_ns must be positive")
        self.window_ns = window_ns
        self._points: deque[tuple[int, int]] = deque()

    def reset(self) -> None:
        self._points.clear()

    def add(self, newest_tick: int, received_perf_ns: int) -> None:
        self._points.append((newest_tick, received_perf_ns))
        cutoff = received_perf_ns - self.window_ns
        while self._points[0][1] < cutoff:
            self._points.popleft()

    def offset_ns(self, fit: "ClockFit") -> int:
        """Floor against fit, which must not already carry an offset."""
        if not self._points:
            return 0
        floor = min(arrival - fit.pc_ns(tick) for tick, arrival in self._points)
        # Never move samples earlier than the clock exchange places them.
        return max(0, floor)


class PacketClockEstimator:
    """Fit sensor ticks to packet arrival time when clock exchanges are absent."""

    def __init__(self, tick_hz: float = NOMINAL_TICK_HZ):
        if (
            isinstance(tick_hz, bool)
            or not isinstance(tick_hz, (int, float))
            or not isfinite(tick_hz)
            or tick_hz <= 0
        ):
            raise ValueError("Sensor tick rate must be a positive finite number")
        self.tick_hz = tick_hz
        self.reset()

    def reset(self) -> None:
        self.count = 0
        self.tick_origin: int | None = None
        self.host_origin_ns: int | None = None
        self._sum_x = 0.0
        self._sum_y = 0.0
        self._sum_xx = 0.0
        self._sum_xy = 0.0
        self._min_tick: int | None = None
        self._max_tick: int | None = None

    def add(self, sensor_tick: int, received_perf_ns: int) -> None:
        if not isinstance(sensor_tick, int) or sensor_tick < 0:
            raise ValueError("Expanded sensor tick must be a non-negative integer")
        if not isinstance(received_perf_ns, int) or received_perf_ns < 0:
            raise ValueError("Packet receive time must be a non-negative integer")
        if self.tick_origin is None:
            self.tick_origin = sensor_tick
            self.host_origin_ns = received_perf_ns
        assert self.host_origin_ns is not None
        x = float(sensor_tick - self.tick_origin)
        y = float(received_perf_ns - self.host_origin_ns)
        self.count += 1
        self._sum_x += x
        self._sum_y += y
        self._sum_xx += x * x
        self._sum_xy += x * y
        self._min_tick = sensor_tick if self._min_tick is None else min(self._min_tick, sensor_tick)
        self._max_tick = sensor_tick if self._max_tick is None else max(self._max_tick, sensor_tick)

    def fit(self) -> ClockFit:
        if not self.count or self.tick_origin is None or self.host_origin_ns is None:
            raise NoSyncObservations("No packet timing observations")
        nominal_ns_per_tick = 1_000_000_000 / self.tick_hz
        denominator = self._sum_xx - self._sum_x * self._sum_x / self.count
        numerator = self._sum_xy - self._sum_x * self._sum_y / self.count
        tick_span = (self._max_tick or 0) - (self._min_tick or 0)
        if tick_span >= self.tick_hz * 30 and denominator > 0:
            ns_per_tick = numerator / denominator
            if not isfinite(ns_per_tick) or ns_per_tick <= 0:
                ns_per_tick = nominal_ns_per_tick
        else:
            ns_per_tick = nominal_ns_per_tick
        mean_x = self._sum_x / self.count
        mean_y = self._sum_y / self.count
        pc_origin_ns = self.host_origin_ns + mean_y - mean_x * ns_per_tick
        return ClockFit(
            ns_per_tick,
            float(self.tick_origin),
            pc_origin_ns,
            self.count,
            nominal_ns_per_tick,
            "packet_arrival",
        )


class SampleCounterClock:
    """Use unwrapped legacy sample counters and PC packet arrival times."""

    def __init__(self, sample_rate: int):
        self.packet_clock = PacketClockEstimator(sample_rate)
        self.reset()

    def reset(self) -> None:
        self.last_counter: int | None = None
        self.sample_index = 0
        self.packet_clock.reset()

    def expand(self, counters, received_perf_ns: int) -> list[int]:
        indices = []
        for counter in counters:
            counter = int(counter)
            if self.last_counter is not None:
                self.sample_index += (counter - self.last_counter) % EXG_COUNTER_MODULUS
            indices.append(self.sample_index)
            self.last_counter = counter
        self.packet_clock.add(indices[-1], received_perf_ns)
        return indices

    def fit(self) -> ClockFit:
        return replace(self.packet_clock.fit(), source=HOST_SAMPLE_COUNTER)


def anchor_epoch_ns(epoch_ns, perf_counter_ns, target_perf_ns):
    return epoch_ns + target_perf_ns - perf_counter_ns


@dataclass(frozen=True)
class SyncConfig:
    sensor_tick_hz: int
    initial_exchanges: int
    exchange_interval_ms: int
    background_interval_s: float
    background_exchanges: int
    final_exchanges: int
    response_timeout_ms: int
    lowest_rtt_fraction: float


def load_sync_config(path: str | Path) -> SyncConfig:
    with Path(path).open(encoding="utf-8") as config_file:
        values = yaml.safe_load(config_file)
    if not isinstance(values, dict):
        raise ValueError("Synchronization config must be a YAML mapping")
    integer_fields = (
        "sensor_tick_hz", "initial_exchanges", "exchange_interval_ms",
        "background_exchanges", "final_exchanges",
        "response_timeout_ms",
    )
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
    return SyncConfig(**{name: values[name] for name in SyncConfig.__dataclass_fields__})
