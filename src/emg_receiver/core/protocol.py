"""Wire definitions and streaming parser for the timestamped EXG protocol."""

from dataclasses import dataclass
from datetime import datetime
import struct

import numpy as np


PACKET_LEN = 232
EXG_COUNTER_MODULUS = 250
LEGACY_ACC_PACKET_LEN = 22
DATA_MAGIC = b"\xad\xde"
DATA_VERSION = b"TS01"
DATA_PREFIX = DATA_MAGIC + DATA_VERSION
DATA_TRAILER = b"\xef\xbe"
SYNC_REQUEST_PREFIX = b"SY01"
SYNC_RESPONSE_PREFIX = b"SR01"
SYNC_RESPONSE_LEN = 14
RX_UUID = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
TX_UUID = "6e400003-b5a3-f393-e0a9-e50e24dcca9e"


@dataclass(frozen=True)
class DataFrame:
    payload: bytes
    received_perf_ns: int


@dataclass(frozen=True)
class AccDataFrame:
    payload: bytes
    received_perf_ns: int


@dataclass(frozen=True)
class LegacyDataFrame:
    payload: bytes
    received_perf_ns: int


@dataclass(frozen=True)
class SyncResponse:
    sync_id: int
    m2: int
    m3: int
    received_perf_ns: int


@dataclass(frozen=True)
class DecodedPacket:
    first_tick: int
    last_tick: int
    counters: np.ndarray
    channels: np.ndarray


def build_sync_request(sync_id: int) -> bytes:
    if not 0 <= sync_id <= 0xFFFF:
        raise ValueError("sync_id must fit in uint16")
    return SYNC_REQUEST_PREFIX + struct.pack("<H", sync_id)


def build_datetime_command(now: datetime) -> bytes:
    return bytes((
        0x55, 0x03, 0x06, (now.year - 2000) & 0xFF,
        now.month & 0xFF, now.day & 0xFF, now.hour & 0xFF,
        now.minute & 0xFF, now.second & 0xFF, 0xAA,
    ))


def valid_data_frame(frame: bytes) -> bool:
    if len(frame) != PACKET_LEN or not frame.startswith(DATA_PREFIX):
        return False
    return frame[228:230] == DATA_TRAILER or frame[230:232] == DATA_TRAILER


def valid_legacy_data_frame(frame: bytes) -> bool:
    return (
        len(frame) == PACKET_LEN
        and frame.startswith(DATA_MAGIC)
        and not frame.startswith(DATA_PREFIX)
        and (frame[228:230] == DATA_TRAILER or frame[230:232] == DATA_TRAILER)
    )


def decode_data_frame(frame: bytes, gain: int = 24) -> DecodedPacket:
    """Decode the four TS01 EXG channels without assigning a clock epoch."""
    if gain <= 0:
        raise ValueError("gain must be positive")
    if not valid_data_frame(frame):
        raise ValueError("invalid TS01 frame")
    first_tick = int.from_bytes(frame[6:10], "little")
    last_tick = int.from_bytes(frame[10:14], "little")
    if first_tick >= 1 << 24 or last_tick >= 1 << 24:
        raise ValueError("packet sensor ticks must be 24-bit unsigned integers")
    counters, channels = _decode_exg_channels(frame, gain)
    return DecodedPacket(first_tick, last_tick, counters, channels)


def decode_legacy_exg_frame(frame: bytes, gain: int = 24) -> tuple[np.ndarray, np.ndarray]:
    """Decode the same four channels when bytes 2–19 contain legacy ACC."""
    if gain <= 0:
        raise ValueError("gain must be positive")
    if not valid_legacy_data_frame(frame):
        raise ValueError("invalid legacy EXG frame")
    return _decode_exg_channels(frame, gain)


def _decode_exg_channels(frame: bytes, gain: int) -> tuple[np.ndarray, np.ndarray]:
    channels = np.empty((4, 13), dtype=np.float64)
    reference_counters = None
    for channel_index in range(4):
        offset = 20 + channel_index * 52
        records = np.frombuffer(frame[offset:offset + 52], dtype=np.uint8).reshape(13, 4)
        counters = records[:, 3].copy()
        if reference_counters is None:
            reference_counters = counters
        elif not np.array_equal(reference_counters, counters):
            raise ValueError("EXG channel counters disagree")
        values = (
            records[:, 0].astype(np.int64)
            | records[:, 1].astype(np.int64) << 8
            | records[:, 2].astype(np.int64) << 16
        )
        values[values >= 1 << 23] -= 1 << 24
        channels[channel_index] = values * 4.5 / gain / (2**23)
    assert reference_counters is not None
    counters_tuple = tuple(int(value) for value in reference_counters)
    if any(not 1 <= value <= EXG_COUNTER_MODULUS for value in counters_tuple):
        raise ValueError("EXG sample counter is out of range")
    if any(right != left % EXG_COUNTER_MODULUS + 1 for left, right in zip(counters_tuple, counters_tuple[1:])):
        raise ValueError("EXG sample counters are not consecutive")
    return reference_counters, channels


def decode_legacy_acc_frame(frame: bytes) -> np.ndarray:
    """Decode ACC from either legacy ACC-only or combined 232-byte packets."""
    valid_acc_only = (
        len(frame) == LEGACY_ACC_PACKET_LEN and frame[20:22] == DATA_TRAILER
    )
    valid_combined = (
        len(frame) == PACKET_LEN
        and (frame[228:230] == DATA_TRAILER or frame[230:232] == DATA_TRAILER)
    )
    if not frame.startswith(DATA_MAGIC) or not (valid_acc_only or valid_combined):
        raise ValueError("invalid legacy ACC frame")
    return np.frombuffer(frame[2:20], dtype="<i2").reshape(3, 3).copy()


class NUSStreamParser:
    """Recover timestamped or legacy EXG, ACC and SR01 messages."""

    def __init__(self) -> None:
        self.buffer = bytearray()
        self.discarded_bytes = 0

    def reset(self) -> None:
        self.buffer.clear()
        self.discarded_bytes = 0

    def feed(
        self, data: bytes | bytearray, received_perf_ns: int
    ) -> list[DataFrame | LegacyDataFrame | AccDataFrame | SyncResponse]:
        self.buffer.extend(data)
        messages: list[DataFrame | LegacyDataFrame | AccDataFrame | SyncResponse] = []
        while self.buffer:
            if self.buffer.startswith(DATA_PREFIX):
                if len(self.buffer) < PACKET_LEN:
                    break
                frame = bytes(self.buffer[:PACKET_LEN])
                if valid_data_frame(frame):
                    del self.buffer[:PACKET_LEN]
                    messages.append(DataFrame(frame, received_perf_ns))
                    continue
                self._discard(1)
                continue
            if self.buffer.startswith(DATA_MAGIC):
                # The original firmware can send an independent 22-byte ACC
                # packet with the same AD DE head as EXG.  TS01 is checked
                # above first, so its timestamp bytes are never read as ACC.
                if len(self.buffer) < len(DATA_PREFIX):
                    break
                frame = bytes(self.buffer[:PACKET_LEN])
                if valid_legacy_data_frame(frame):
                    del self.buffer[:PACKET_LEN]
                    messages.append(LegacyDataFrame(frame, received_perf_ns))
                    continue
                if len(self.buffer) < LEGACY_ACC_PACKET_LEN:
                    break
                frame = bytes(self.buffer[:LEGACY_ACC_PACKET_LEN])
                if frame[20:22] == DATA_TRAILER:
                    del self.buffer[:LEGACY_ACC_PACKET_LEN]
                    messages.append(AccDataFrame(frame, received_perf_ns))
                    continue
                # In the legacy combined format byte 20 begins EXG, while the
                # packet trailer is at byte 228.  Wait for the whole frame
                # before deciding that an AD DE prefix was noise.
                if len(self.buffer) < PACKET_LEN:
                    break
                self._discard(1)
                continue
            if self.buffer.startswith(SYNC_RESPONSE_PREFIX):
                if len(self.buffer) < SYNC_RESPONSE_LEN:
                    break
                response = bytes(self.buffer[:SYNC_RESPONSE_LEN])
                del self.buffer[:SYNC_RESPONSE_LEN]
                sync_id, m2, m3 = struct.unpack_from("<HII", response, 4)
                messages.append(SyncResponse(sync_id, m2, m3, received_perf_ns))
                continue
            offsets = [
                offset
                for offset in (
                    self.buffer.find(DATA_MAGIC, 1),
                    self.buffer.find(SYNC_RESPONSE_PREFIX, 1),
                )
                if offset >= 0
            ]
            if offsets:
                self._discard(min(offsets))
                continue
            keep = 0
            for signature in (DATA_MAGIC, SYNC_RESPONSE_PREFIX):
                for length in range(1, min(len(signature), len(self.buffer)) + 1):
                    if self.buffer[-length:] == signature[:length]:
                        keep = max(keep, length)
            discard = len(self.buffer) - keep
            if discard:
                self._discard(discard)
            break
        return messages

    def _discard(self, count: int) -> None:
        del self.buffer[:count]
        self.discarded_bytes += count
