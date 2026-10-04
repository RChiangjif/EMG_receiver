import contextlib
import io
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from diagnose_time_sync import ProtocolCapture
from protocol import DataFrame, NUSStreamParser, SyncResponse


def timed_frame():
    frame = bytearray(232)
    frame[:2] = b"\xad\xde"
    frame[2:6] = b"TS01"
    struct.pack_into("<II", frame, 6, (1 << 24) - 800, 773)
    counters = [249, 250, *range(1, 12)]
    for channel in range(4):
        for index, counter in enumerate(counters):
            frame[20 + channel * 52 + index * 4 + 3] = counter
    frame[228:230] = b"\xef\xbe"
    return frame


class CaptureTests(unittest.IsolatedAsyncioTestCase):
    async def test_receiver_parser_handles_fragmented_and_coalesced_messages(self):
        parser = NUSStreamParser()
        stream = b"noise" + timed_frame() + b"SR01" + struct.pack("<HII", 7, 120, 130)
        messages = []
        for index in range(0, len(stream), 11):
            messages.extend(parser.feed(stream[index:index + 11], index))
        self.assertEqual(len(messages), 2)
        self.assertIsInstance(messages[0], DataFrame)
        self.assertIsInstance(messages[1], SyncResponse)
        self.assertEqual((messages[1].sync_id, messages[1].m2, messages[1].m3),
                         (7, 120, 130))
        self.assertEqual(parser.buffer, b"")
        self.assertEqual(parser.discarded_bytes, 5)

    async def test_fragmented_stream_and_sync_reply(self):
        import asyncio
        capture = ProtocolCapture(None)
        future = asyncio.get_running_loop().create_future()
        capture.pending[7] = future
        stream = b"noise" + timed_frame() + b"SR01" + struct.pack("<HII", 7, 120, 130)
        with contextlib.redirect_stdout(io.StringIO()):
            for index in range(0, len(stream), 9):
                capture.notify(None, stream[index:index + 9])
        self.assertEqual(capture.frames["TS01"], 1)
        self.assertEqual(capture.packet_spans, [1573])
        self.assertEqual(future.result()[:2], (120, 130))
        self.assertEqual(capture.buffer, b"")

    async def test_legacy_frame_is_not_timed_data(self):
        capture = ProtocolCapture(None)
        frame = timed_frame()
        frame[2:6] = b"\x00" * 4
        with contextlib.redirect_stdout(io.StringIO()):
            capture.notify(None, frame)
        self.assertEqual(capture.frames["legacy_232"], 1)
        self.assertFalse(capture.summary()["protocol_compatible"])

    async def test_invalid_channel_counter_is_rejected(self):
        capture = ProtocolCapture(None)
        frame = timed_frame()
        frame[20 + 52 + 3] = 100
        with contextlib.redirect_stdout(io.StringIO()):
            capture.notify(None, frame)
        self.assertEqual(capture.frames["invalid_TS01"], 1)
        self.assertEqual(capture.packet_spans, [])

    async def test_clock_reset_separates_frequency_estimates(self):
        capture = ProtocolCapture(None)
        for host_seconds, first in ((0, 100_000), (1, 132_768),
                                     (2, 1_000), (3, 33_768), (4, 66_536)):
            frame = timed_frame()
            struct.pack_into("<II", frame, 6, first, first + 1573)
            capture.read_frame(frame, host_seconds * 1_000_000_000)
        summary = capture.summary()
        self.assertEqual(summary["tick_clock_resets"], 1)
        self.assertEqual(summary["tick_observation_seconds"], 2)
        self.assertEqual(summary["observed_tick_hz_vs_pc"], 32768)

    async def test_sample_rate_is_independent_of_counter_modulus_and_pc_clock(self):
        capture = ProtocolCapture(None)
        for packet_index in range(25):
            frame = timed_frame()
            first = 1_000 + packet_index * 13 * 128
            struct.pack_into("<II", frame, 6, first, first + 12 * 128)
            for channel in range(4):
                for sample_index in range(13):
                    frame[20 + channel * 52 + sample_index * 4 + 3] = (packet_index * 13 + sample_index) % 250 + 1
            capture.read_frame(frame, packet_index * 54_843_750)
        capture.windows_clock_points = [(0, 10_000_000, 0),
                                        (100_000_000, 10_000_000, 10_800_000_000)]
        summary = capture.summary()
        self.assertAlmostEqual(summary["sample_rate_hz_vs_windows_qpc"], 256)
        self.assertAlmostEqual(summary["sample_rate_hz_using_nominal_32768_tick"], 256)
        self.assertAlmostEqual(summary["wsl_clock_rate_error_percent"], 8)
        self.assertEqual(summary["counter_discontinuities"], 0)
        self.assertEqual(summary["continuous_sample_intervals"], 24 * 13)


if __name__ == "__main__":
    unittest.main()
