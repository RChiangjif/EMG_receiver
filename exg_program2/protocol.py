"""Wire definitions and streaming parser for the timestamped EXG NUS protocol."""

from dataclasses import dataclass
import struct


PACKET_LEN = 232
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
class SyncResponse:
    sync_id: int
    m2: int
    m3: int
    received_perf_ns: int


def build_sync_request(sync_id: int) -> bytes:
    if not 0 <= sync_id <= 0xFFFF:
        raise ValueError("sync_id must fit in uint16")
    return SYNC_REQUEST_PREFIX + struct.pack("<H", sync_id)


def build_datetime_command(now) -> bytes:
    """Build the legacy second-resolution calendar command."""
    return bytes([
        0x55,
        0x03,
        0x06,
        (now.year - 2000) & 0xFF,
        now.month & 0xFF,
        now.day & 0xFF,
        now.hour & 0xFF,
        now.minute & 0xFF,
        now.second & 0xFF,
        0xAA,
    ])


def valid_data_frame(frame: bytes) -> bool:
    if len(frame) != PACKET_LEN or not frame.startswith(DATA_PREFIX):
        return False
    # The captured TS01 stream uses bytes 228..229.  The older BAT layout in
    # the vendor receiver placed the same trailer at bytes 230..231.
    return frame[228:230] == DATA_TRAILER or frame[230:232] == DATA_TRAILER


class NUSStreamParser:
    """Recover TS01 and SR01 messages across arbitrary BLE notifications.

    BLE notifications happened to contain exactly one message in the measured
    firmware, but ATT does not make that a safe framing contract for a byte
    protocol.  Keeping one parser also prevents an interleaved SR01 reply from
    shifting all later 232-byte data frames.
    """

    def __init__(self):
        self.buffer = bytearray()
        self.discarded_bytes = 0

    def reset(self):
        self.buffer.clear()
        self.discarded_bytes = 0

    def feed(self, data, received_perf_ns: int):
        self.buffer.extend(data)
        messages = []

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

            if self.buffer.startswith(SYNC_RESPONSE_PREFIX):
                if len(self.buffer) < SYNC_RESPONSE_LEN:
                    break
                response = bytes(self.buffer[:SYNC_RESPONSE_LEN])
                del self.buffer[:SYNC_RESPONSE_LEN]
                sync_id, m2, m3 = struct.unpack_from("<HII", response, 4)
                messages.append(SyncResponse(sync_id, m2, m3, received_perf_ns))
                continue

            next_offsets = [
                offset
                for offset in (
                    self.buffer.find(DATA_PREFIX, 1),
                    self.buffer.find(SYNC_RESPONSE_PREFIX, 1),
                )
                if offset >= 0
            ]
            if next_offsets:
                self._discard(min(next_offsets))
                continue

            # Preserve the longest suffix which could be the beginning of a
            # message signature.  Everything before it is proven noise.
            keep = 0
            for signature in (DATA_PREFIX, SYNC_RESPONSE_PREFIX):
                for length in range(1, min(len(signature), len(self.buffer)) + 1):
                    if self.buffer[-length:] == signature[:length]:
                        keep = max(keep, length)
            discard = len(self.buffer) - keep
            if discard:
                self._discard(discard)
            break

        return messages

    def _discard(self, count: int):
        del self.buffer[:count]
        self.discarded_bytes += count
