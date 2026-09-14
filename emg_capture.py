"""Headless BLE capture used by the synchronized dataset recorder."""

from __future__ import annotations

import asyncio
import sys
import threading
from datetime import datetime
from typing import Callable

if sys.platform == "win32":
    sys.coinit_flags = 0
    from bleak.backends.winrt.util import allow_sta

    allow_sta()

import numpy as np
from bleak import BleakClient, BleakScanner


PACKET_LEN = 232
SAMPLE_ID_MODULUS = 250
FS_EXG = 250.0
RX_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

# Set each constant to True only when that physical input is in use. Disabled
# inputs remain in the CSV/NPZ schema but are overwritten with 0.0.
EMG_INPUT_1_HAS_VALUE = True
EMG_INPUT_2_HAS_VALUE = False
EMG_INPUT_3_HAS_VALUE = False
EMG_INPUT_4_HAS_VALUE = False
EMG_INPUT_HAS_VALUE = (
    EMG_INPUT_1_HAS_VALUE,
    EMG_INPUT_2_HAS_VALUE,
    EMG_INPUT_3_HAS_VALUE,
    EMG_INPUT_4_HAS_VALUE,
)


def decode_packet(packet: bytes | bytearray | np.ndarray, gain: int = 24) -> tuple[np.ndarray, np.ndarray]:
    """Decode one normal-mode board packet into (13 x 4 EMG, sample IDs)."""
    packet = np.asarray(packet, dtype=np.uint8)
    if len(packet) != PACKET_LEN:
        raise ValueError(f"expected {PACKET_LEN} bytes, received {len(packet)}")
    if not (packet[1] == 0xDE and packet[-4] == 0xEF and packet[-3] == 0xBE):
        raise ValueError("invalid EXG packet markers")

    offset = 2 + 18  # header plus three 3-sample int16 accelerometer axes
    decoded: list[np.ndarray] = []
    sample_ids: np.ndarray | None = None
    for _ in range(4):
        values = packet[offset : offset + 52].reshape(13, 4).astype(np.int64)
        offset += 52
        ids = values[:, 3].astype(np.uint8)
        if sample_ids is None:
            sample_ids = ids
        elif not np.array_equal(sample_ids, ids):
            raise ValueError("sample counters differ between EXG channels")
        raw = values[:, 2] * (16**4) + values[:, 1] * (16**2) + values[:, 0]
        raw[raw >= (16**6) // 2] -= 16**6
        decoded.append(raw * 4.5 / gain / (2**23))
    assert sample_ids is not None
    return np.column_stack(decoded), sample_ids


def sample_id_step(previous: int, current: int) -> int:
    """Return elapsed sample ticks for the board's 1..250 wrapping counter."""
    return (current - previous) % SAMPLE_ID_MODULUS


def zero_inactive_emg_inputs(channels: np.ndarray) -> np.ndarray:
    """Copy four-channel samples and force every disabled input to zero."""
    channels = np.asarray(channels)
    if channels.ndim != 2 or channels.shape[1] != len(EMG_INPUT_HAS_VALUE):
        raise ValueError("EMG samples must have shape [samples, 4]")
    output = channels.copy()
    for channel_index, has_value in enumerate(EMG_INPUT_HAS_VALUE):
        if not has_value:
            output[:, channel_index] = 0.0
    return output


class EMGCapture:
    """Connect in a worker thread and retain device-clocked samples in memory."""

    def __init__(
        self,
        device_name: str,
        *,
        scan_timeout: float = 8.0,
        status_callback: Callable[[str], None] | None = None,
    ) -> None:
        self.device_name = device_name
        self.scan_timeout = scan_timeout
        self.status_callback = status_callback or (lambda message: None)
        self.ready = threading.Event()
        self._recording = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._lock = threading.Lock()
        self._raw_buffer = bytearray()
        self._times: list[np.ndarray] = []
        self._sample_ids: list[np.ndarray] = []
        self._channels: list[np.ndarray] = []
        self._last_sample_id: int | None = None
        self._unwrapped_index = 0
        self.error: BaseException | None = None

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("EMG capture worker has already been started")
        self._thread = threading.Thread(target=self._thread_main, name="emg-ble", daemon=True)
        self._thread.start()

    def wait_until_ready(self, timeout: float) -> None:
        if not self.ready.wait(timeout):
            if self.error is not None:
                raise RuntimeError(f"EMG connection failed: {self.error}") from self.error
            raise TimeoutError(f"timed out waiting for BLE device {self.device_name!r}")
        if self.error is not None:
            raise RuntimeError(f"EMG connection failed: {self.error}") from self.error

    def begin_recording(self) -> None:
        if not self.ready.is_set() or self.error is not None:
            raise RuntimeError("EMG device is not ready")
        with self._lock:
            self._times.clear()
            self._sample_ids.clear()
            self._channels.clear()
            self._last_sample_id = None
            self._unwrapped_index = 0
        self._recording.set()

    def end_recording(self) -> None:
        self._recording.clear()

    def snapshot(self) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        with self._lock:
            if not self._times:
                return (
                    np.empty(0, dtype=float),
                    np.empty(0, dtype=np.uint8),
                    np.empty((0, 4), dtype=float),
                )
            return (
                np.concatenate(self._times),
                np.concatenate(self._sample_ids),
                np.concatenate(self._channels),
            )

    def tail_snapshot(self, maximum_samples: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Return at most the latest ``maximum_samples`` without copying the full capture."""
        if maximum_samples <= 0:
            raise ValueError("maximum_samples must be positive")
        with self._lock:
            if not self._times:
                return (
                    np.empty(0, dtype=float),
                    np.empty(0, dtype=np.uint8),
                    np.empty((0, 4), dtype=float),
                )
            selected: list[tuple[np.ndarray, np.ndarray, np.ndarray]] = []
            remaining = maximum_samples
            for times, sample_ids, channels in zip(
                reversed(self._times),
                reversed(self._sample_ids),
                reversed(self._channels),
            ):
                take = min(remaining, len(times))
                selected.append((times[-take:], sample_ids[-take:], channels[-take:]))
                remaining -= take
                if remaining == 0:
                    break
            selected.reverse()
            return (
                np.concatenate([item[0] for item in selected]),
                np.concatenate([item[1] for item in selected]),
                np.concatenate([item[2] for item in selected]),
            )

    @property
    def sample_count(self) -> int:
        with self._lock:
            return sum(len(chunk) for chunk in self._times)

    def check_error(self) -> None:
        if self.error is not None:
            raise RuntimeError(f"EMG capture stopped: {self.error}") from self.error

    def close(self, timeout: float = 5.0) -> None:
        self._recording.clear()
        self._stop.set()
        if self._thread is not None and self._thread.is_alive():
            self._thread.join(timeout=timeout)

    def _status(self, message: str) -> None:
        self.status_callback(message)

    @staticmethod
    def _datetime_command() -> bytes:
        now = datetime.now()
        return bytes(
            [
                0x55,
                0x03,
                0x06,
                (now.year - 2000) & 0xFF,
                now.month,
                now.day,
                now.hour,
                now.minute,
                now.second,
                0xAA,
            ]
        )

    async def _write_command(self, client: BleakClient, data: bytes) -> None:
        try:
            await client.write_gatt_char(RX_UUID, data, response=True)
        except Exception:
            await client.write_gatt_char(RX_UUID, data, response=False)

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._async_main())
        except BaseException as error:
            if not self._stop.is_set():
                self.error = error
                self._status(f"error: {error}")
            self.ready.set()

    async def _async_main(self) -> None:
        self._status(f"scanning for {self.device_name}")
        devices = await BleakScanner.discover(timeout=self.scan_timeout)
        device = next((candidate for candidate in devices if candidate.name == self.device_name), None)
        if device is None:
            raise RuntimeError(f"BLE device {self.device_name!r} was not found")

        self._status(f"connecting to {device.name} ({device.address})")
        async with BleakClient(device.address) as client:
            await client.start_notify(TX_UUID, self._notification)
            await asyncio.sleep(0.2)
            await self._write_command(client, self._datetime_command())
            self._raw_buffer.clear()
            self.ready.set()
            self._status("connected; waiting to record")
            while not self._stop.is_set():
                if not client.is_connected:
                    raise RuntimeError("BLE device disconnected")
                await asyncio.sleep(0.05)
            await client.stop_notify(TX_UUID)

    def _notification(self, _sender, data: bytearray) -> None:
        self._raw_buffer.extend(data)
        while len(self._raw_buffer) >= PACKET_LEN:
            candidate = self._raw_buffer[:PACKET_LEN]
            try:
                channels, sample_ids = decode_packet(candidate)
            except ValueError:
                # BLE chunks are normally packet-aligned.  Dropping one byte
                # here also makes recovery deterministic after a partial chunk.
                del self._raw_buffer[0]
                continue
            del self._raw_buffer[:PACKET_LEN]
            if not self._recording.is_set():
                continue
            with self._lock:
                indices = np.empty(len(sample_ids), dtype=np.int64)
                for index, sample_id in enumerate(sample_ids):
                    raw_id = int(sample_id)
                    if self._last_sample_id is not None:
                        self._unwrapped_index += sample_id_step(self._last_sample_id, raw_id)
                    indices[index] = self._unwrapped_index
                    self._last_sample_id = raw_id
                self._times.append(indices.astype(float) / FS_EXG)
                self._sample_ids.append(sample_ids.copy())
                self._channels.append(channels.copy())

    def __enter__(self) -> EMGCapture:
        self.start()
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        self.close()
