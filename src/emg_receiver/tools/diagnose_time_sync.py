"""Capture BLE protocol and clock evidence without starting the web UI."""

import argparse
import asyncio
import json
import statistics
import struct
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

from bleak import BleakClient, BleakScanner

from emg_receiver.constants import DEFAULT_DEVICE_NAME
from emg_receiver.core.protocol import (
    RX_UUID,
    TX_UUID,
    build_datetime_command,
    build_sync_request,
)
from emg_receiver.core.time_sync import TICK_MODULUS


def tick_rate(points):
    if len(points) < 2:
        return None
    start_host, start_tick = points[0]
    xs = [(host - start_host) / 1e9 for host, _ in points]
    ys = [tick - start_tick for _, tick in points]
    mean_x, mean_y = statistics.mean(xs), statistics.mean(ys)
    denominator = sum((x - mean_x) ** 2 for x in xs)
    if not denominator:
        return None
    slope = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
    return slope, xs[-1]


class ProtocolCapture:
    def __init__(self, output):
        self.output = output
        self.buffer = bytearray()
        self.notifications = 0
        self.frames = Counter()
        self.packet_spans = []
        self.tick_points = []
        self.tick_segments = []
        self.pending = {}
        self.exchanges = []
        self.windows_clock_points = []
        self.sample_packets = []

    def log(self, kind, **values):
        if self.output:
            self.output.write(json.dumps({"kind": kind, **values}) + "\n")
            self.output.flush()

    def notify(self, sender, data):
        host_ns = time.perf_counter_ns()
        self.notifications += 1
        self.log("notification", host_ns=host_ns, epoch_ns=time.time_ns(), hex=bytes(data).hex())
        if self.notifications <= 3:
            print(f"Notification: {len(data)} bytes; head={bytes(data[:24]).hex(' ')}", flush=True)
        self.buffer.extend(data)
        while self.buffer:
            if self.buffer.startswith(b"SR01"):
                if len(self.buffer) < 14:
                    break
                sync_id, m2, m3 = struct.unpack_from("<HII", self.buffer, 4)
                del self.buffer[:14]
                self.log("sync_response", sync_id=sync_id, m2=m2, m3=m3, p4=host_ns)
                future = self.pending.get(sync_id)
                if future is not None and not future.done():
                    future.set_result((m2, m3, host_ns))
            elif self.buffer.startswith(b"\xad\xde"):
                if len(self.buffer) < 232:
                    break
                frame = bytes(self.buffer[:232])
                if frame[228:230] != b"\xef\xbe" and frame[230:232] != b"\xef\xbe":
                    del self.buffer[0]
                    continue
                del self.buffer[:232]
                self.read_frame(frame, host_ns)
            else:
                # Preserve incomplete magic prefixes across notifications.
                if len(self.buffer) < 4 and (b"SR01".startswith(self.buffer)
                                             or b"\xad\xde".startswith(self.buffer)):
                    break
                del self.buffer[0]

    def read_frame(self, frame, host_ns):
        kind = "legacy_232"
        if frame[2:6] == b"TS01":
            first, last = struct.unpack_from("<II", frame, 6)
            channels = [tuple(frame[20 + channel * 52 + 3:20 + (channel + 1) * 52:4])
                        for channel in range(4)]
            counters = channels[0]
            span = (last - first) % TICK_MODULUS
            valid = (first < TICK_MODULUS and last < TICK_MODULUS
                     and 12 <= span < TICK_MODULUS // 2
                     and all(channel == counters for channel in channels)
                     and all(1 <= counter <= 250 for counter in counters)
                     and all(b == a % 250 + 1 for a, b in zip(counters, counters[1:])))
            kind = "TS01" if valid else "invalid_TS01"
            if valid:
                self.packet_spans.append(span)
                if not self.tick_points:
                    expanded = last
                else:
                    previous = self.tick_points[-1][1]
                    distance = (last - previous + TICK_MODULUS // 2) % TICK_MODULUS - TICK_MODULUS // 2
                    if distance < 0:
                        self.tick_segments.append(self.tick_points)
                        self.tick_points = []
                        expanded = last
                        self.log("tick_clock_reset", host_ns=host_ns, previous_tick=previous, raw_tick=last)
                    else:
                        expanded = previous + distance
                self.tick_points.append((host_ns, expanded))
                self.sample_packets.append((host_ns, expanded, counters, span, len(self.tick_segments)))
            self.log("packet", protocol=kind, first_tick=first, last_tick=last,
                     counters=counters, host_ns=host_ns)
        self.frames[kind] += 1

    async def exchange(self, client, sync_id, timeout):
        future = asyncio.get_running_loop().create_future()
        self.pending[sync_id] = future
        p1 = time.perf_counter_ns()
        self.log("sync_request", sync_id=sync_id, p1=p1)
        try:
            await client.write_gatt_char(
                RX_UUID, build_sync_request(sync_id), response=False
            )
            m2, m3, p4 = await asyncio.wait_for(future, timeout)
            valid = m2 < TICK_MODULUS and m3 < TICK_MODULUS and ((m3 - m2) % TICK_MODULUS) < TICK_MODULUS // 2
            observation = {"sync_id": sync_id, "p1": p1, "m2": m2, "m3": m3,
                           "p4": p4, "valid_24_bit_ticks": valid}
            self.exchanges.append(observation)
            self.log("exchange", **observation)
            print(f"SY01 #{sync_id}: SR01 received, RTT={(p4-p1)/1e6:.2f} ms, ticks={m2}/{m3}", flush=True)
        except asyncio.TimeoutError:
            self.log("sync_timeout", sync_id=sync_id)
            print(f"SY01 #{sync_id}: no matching SR01 within {timeout:g} s", flush=True)
        finally:
            self.pending.pop(sync_id, None)
            if not future.done():
                future.cancel()

    def summary(self):
        result = {"notifications": self.notifications, "frames": dict(self.frames),
                  "sync_replies": len(self.exchanges),
                  "valid_sync_replies": sum(o["valid_24_bit_ticks"] for o in self.exchanges),
                  "tick_clock_resets": len(self.tick_segments)}
        if self.packet_spans:
            result["median_packet_span_ticks"] = statistics.median(self.packet_spans)
        segment = max([*self.tick_segments, self.tick_points], key=len)
        estimate = tick_rate(segment)
        if estimate:
            result["observed_tick_hz_vs_pc"], result["tick_observation_seconds"] = estimate
        sync_points = []
        for observation in self.exchanges:
            if not observation["valid_24_bit_ticks"]:
                continue
            m2 = observation["m2"]
            if sync_points:
                previous = sync_points[-1][1]
                distance = (m2 - previous + TICK_MODULUS // 2) % TICK_MODULUS - TICK_MODULUS // 2
                if distance < 0:
                    sync_points = []
                else:
                    m2 = previous + distance
            service_ticks = (observation["m3"] - observation["m2"]) % TICK_MODULUS
            sync_points.append(((observation["p1"] + observation["p4"]) // 2, m2 + service_ticks / 2))
        estimate = tick_rate(sync_points)
        if estimate:
            result["sync_tick_hz_vs_pc"], result["sync_observation_seconds"] = estimate
        sample_segments = []
        current = []
        previous = None
        counter_gaps = tick_gaps = duplicates = 0
        for packet in self.sample_packets:
            host_ns, tick, counters, span, epoch = packet
            if previous is not None:
                distance = tick - previous[1]
                if epoch == previous[4] and distance == 0:
                    duplicates += 1
                    continue
                same_epoch = epoch == previous[4]
                counter_gap = same_epoch and counters[0] != previous[2][-1] % 250 + 1
                # Compare packet gaps with the measured per-sample tick span,
                # without assuming that the sampling rate is exactly 250 Hz.
                tick_gap = same_epoch and distance > 1.5 * max(span, previous[3]) * 13 / 12
                counter_gaps += bool(counter_gap)
                tick_gaps += bool(tick_gap)
                if not same_epoch or counter_gap or tick_gap:
                    if current:
                        sample_segments.append(current)
                    current = []
            current.append((host_ns, tick, 13 * len(current)))
            previous = packet
        if current:
            sample_segments.append(current)
        result["counter_discontinuities"] = counter_gaps
        result["large_packet_tick_gaps"] = tick_gaps
        result["duplicate_packets"] = duplicates
        if sample_segments:
            samples = max(sample_segments, key=len)
            result["continuous_sample_packets"] = len(samples)
            result["continuous_sample_intervals"] = (len(samples) - 1) * 13
            estimate = tick_rate([(host, index) for host, _, index in samples])
            if estimate:
                result["sample_rate_hz_vs_pc"], result["sample_observation_seconds"] = estimate
            estimate = tick_rate([(tick * 1_000_000_000, index) for _, tick, index in samples])
            if estimate:
                result["samples_per_sensor_tick"] = estimate[0]
                result["sample_rate_hz_using_nominal_32768_tick"] = estimate[0] * 32768
            for name, half in (("first_half", samples[:len(samples)//2]),
                               ("second_half", samples[len(samples)//2:])):
                estimate = tick_rate([(host, index) for host, _, index in half])
                if estimate:
                    result[f"sample_rate_hz_vs_pc_{name}"] = estimate[0]
        if len(self.windows_clock_points) >= 2:
            first = self.windows_clock_points[0]
            xs = [(point[0] - first[0]) / first[1] for point in self.windows_clock_points]
            ys = [(point[2] - first[2]) / 1e9 for point in self.windows_clock_points]
            mean_x, mean_y = statistics.mean(xs), statistics.mean(ys)
            denominator = sum((x - mean_x) ** 2 for x in xs)
            if denominator:
                ratio = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys)) / denominator
                result["wsl_perf_vs_windows_qpc_ratio"] = ratio
                result["wsl_clock_rate_matches_windows"] = abs(ratio - 1) < 0.01
                result["wsl_clock_rate_error_percent"] = (ratio - 1) * 100
                result["wsl_extra_seconds_per_windows_minute"] = (ratio - 1) * 60
                if "observed_tick_hz_vs_pc" in result:
                    result["observed_tick_hz_vs_windows_qpc"] = result["observed_tick_hz_vs_pc"] * ratio
                if "sync_tick_hz_vs_pc" in result:
                    result["sync_tick_hz_vs_windows_qpc"] = result["sync_tick_hz_vs_pc"] * ratio
                for suffix in ("", "_first_half", "_second_half"):
                    if f"sample_rate_hz_vs_pc{suffix}" in result:
                        result[f"sample_rate_hz_vs_windows_qpc{suffix}"] = result[f"sample_rate_hz_vs_pc{suffix}"] * ratio
                offsets = [(point[4] - point[3] * 1_000_000) / 1e6
                           for point in self.windows_clock_points if len(point) >= 5]
                if offsets:
                    result["wsl_epoch_minus_windows_utc_ms"] = {
                        "first": offsets[0], "last": offsets[-1], "median": statistics.median(offsets),
                        "min": min(offsets), "max": max(offsets),
                        "note": "Includes Windows clock sampling and pipe delivery latency; approximate offset only",
                    }
                    complete_points = [point for point in self.windows_clock_points if len(point) >= 5]
                    steps = [((right[4] - left[4]) - (right[2] - left[2])) / 1e6
                             for left, right in zip(complete_points, complete_points[1:])]
                    result["wsl_wall_clock_steps_over_100ms"] = [step for step in steps if abs(step) > 100]
        valid = [o for o in self.exchanges if o["valid_24_bit_ticks"]]
        if valid:
            rtts = [(o["p4"] - o["p1"]) / 1e6 for o in valid]
            ratio = result.get("wsl_perf_vs_windows_qpc_ratio", 1)
            result["sync_rtt_ms_windows_qpc" if self.windows_clock_points else "sync_rtt_ms_pc"] = {
                "min": min(rtts) / ratio, "median": statistics.median(rtts) / ratio,
                "max": max(rtts) / ratio,
            }
        result["protocol_compatible"] = (self.frames["TS01"] > 0
                                         and result["valid_sync_replies"] > 0)
        return result


async def sample_windows_clock(capture, duration):
    """Compare WSL perf_counter to native Windows QPC without changing clocks."""
    powershell = "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    script = (f"for ($i=0; $i -lt {max(4, int(duration * 2))}; $i++) {{ "
              "$wall=[DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds(); "
              "$qpc=[Diagnostics.Stopwatch]::GetTimestamp(); "
              "$frequency=[Diagnostics.Stopwatch]::Frequency; "
              '[Console]::WriteLine("$wall,$qpc,$frequency"); '
              "[Threading.Thread]::Sleep(500) }")
    process = await asyncio.create_subprocess_exec(
        powershell, "-NoProfile", "-Command", script, stdout=asyncio.subprocess.PIPE)
    try:
        while line := await process.stdout.readline():
            host_ns = time.perf_counter_ns()
            wall_ms, qpc, frequency = map(int, line.decode("ascii").strip().split(","))
            epoch_ns = time.time_ns()
            capture.windows_clock_points.append((qpc, frequency, host_ns, wall_ms, epoch_ns))
            capture.log("windows_clock", windows_epoch_ms=wall_ms, qpc=qpc,
                        qpc_frequency=frequency, host_ns=host_ns, epoch_ns=epoch_ns)
        if await process.wait():
            raise RuntimeError("Native Windows clock sampling failed")
    finally:
        if process.returncode is None:
            process.terminate()
            await process.wait()


async def find_device(address: str | None, device_name: str, timeout: float = 10):
    discovered = await BleakScanner.discover(timeout=timeout, return_adv=True)
    items = discovered.values() if isinstance(discovered, dict) else discovered
    for item in items:
        if isinstance(item, tuple):
            device, advertisement = item
            local_name = getattr(advertisement, "local_name", None)
        else:
            device = item
            local_name = None
        identifier = str(getattr(device, "address", ""))
        name = getattr(device, "name", None) or local_name
        if (address and identifier == address) or (not address and name == device_name):
            return device
    return None


async def run(args):
    device = await find_device(args.address, args.device_name)
    if device is None:
        target = args.address or args.device_name
        raise RuntimeError(
            f"BLE device {target!r} was not found; turn it on and close other BLE clients"
        )
    output = Path(args.output).open("x", encoding="utf-8") if args.output else None
    capture = ProtocolCapture(output)
    clock_task = None
    try:
        async with BleakClient(device, timeout=15) as client:
            print(f"Connected: {device.name} ({device.address})", flush=True)
            characteristics = [
                {"uuid": char.uuid, "properties": char.properties}
                for service in client.services for char in service.characteristics
            ]
            capture.log("device", address=device.address, name=device.name,
                        epoch_ns=time.time_ns(), characteristics=characteristics)
            for char in characteristics:
                print(char["uuid"], char["properties"], flush=True)
            await client.start_notify(TX_UUID, capture.notify)
            if args.windows_clock:
                clock_task = asyncio.create_task(sample_windows_clock(capture, args.duration))
            if args.set_device_time:
                now = datetime.now()
                command = build_datetime_command(now)
                characteristic = client.services.get_characteristic(RX_UUID)
                await client.write_gatt_char(characteristic, command,
                                             response="write" in characteristic.properties)
                capture.log("set_device_time", hex=command.hex())
            started = time.monotonic()
            await asyncio.sleep(2)
            for sync_id in range(args.exchanges):
                await capture.exchange(client, sync_id, args.timeout)
                if sync_id + 1 < args.exchanges:
                    await asyncio.sleep(args.interval)
            while time.monotonic() - started < args.duration:
                await asyncio.sleep(min(5, args.duration - (time.monotonic() - started)))
                print(f"Captured {capture.notifications} notifications; frames={dict(capture.frames)}", flush=True)
            await client.stop_notify(TX_UUID)
        if clock_task:
            await clock_task
        summary = capture.summary()
        capture.log("summary", **summary)
        print(json.dumps(summary, indent=2), flush=True)
        if summary.get("wsl_clock_rate_matches_windows") is False:
            print("WSL and Windows clock rates disagree. Absolute sample timestamps are not validated in this environment.")
        if summary["protocol_compatible"]:
            print("TS01 and SR01 observed. Tick rate and timestamp capture semantics still need validation.")
        elif capture.frames["legacy_232"] and not capture.frames["TS01"]:
            print("Legacy-shaped 232-byte frames observed. This stream cannot supply TS01 sample timestamps.")
        else:
            print("Synchronization protocol compatibility has not been established.")
    finally:
        if clock_task and not clock_task.done():
            clock_task.cancel()
            await asyncio.gather(clock_task, return_exceptions=True)
        if output:
            output.close()


def standalone_main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--address", help="Sensor MAC address / platform device identifier")
    parser.add_argument("--device-name", default=DEFAULT_DEVICE_NAME)
    parser.add_argument("--duration", type=float, default=30, help="Capture duration in seconds")
    parser.add_argument("--exchanges", type=int, default=8, help="Number of SY01 requests")
    parser.add_argument("--timeout", type=float, default=1, help="SR01 timeout in seconds")
    parser.add_argument("--interval", type=float, default=0.2, help="Seconds between SY01 requests")
    parser.add_argument("--output", help="New JSONL file for raw notifications and timestamps")
    parser.add_argument("--set-device-time", action="store_true", help="Send the receiver's existing date/time command")
    parser.add_argument("--windows-clock", action="store_true", help="Compare WSL timing with native Windows QPC")
    arguments = parser.parse_args(argv)
    if arguments.duration <= 0 or arguments.exchanges < 0 or arguments.exchanges > 65536 or arguments.timeout <= 0 or arguments.interval < 0:
        parser.error("duration/timeout must be positive and exchanges must be in [0, 65536]")
    try:
        asyncio.run(run(arguments))
    except (OSError, RuntimeError) as error:
        parser.exit(1, f"BLE diagnostic failed: {error}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(standalone_main())
