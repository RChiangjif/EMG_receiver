import struct
import unittest

import numpy as np

from emg_receiver.core.models import ExgBatch
from emg_receiver.core.protocol import (
    DataFrame,
    NUSStreamParser,
    SyncResponse,
    decode_data_frame,
)


def data_frame() -> bytes:
    frame = bytearray(232)
    frame[:2] = b"\xAD\xDE"
    frame[2:6] = b"TS01"
    frame[228:230] = b"\xEF\xBE"
    return bytes(frame)


class ExgBatchTests(unittest.TestCase):
    def test_rejects_channel_length_that_does_not_match_ticks(self):
        with self.assertRaisesRegex(ValueError, "sample count"):
            ExgBatch(
                sensor_ticks=np.array([1, 2], dtype=np.uint64),
                counters=np.array([1, 2], dtype=np.uint8),
                channels=np.zeros((4, 1)),
                received_perf_ns=100,
            )

    def test_reports_sample_and_channel_count(self):
        batch = ExgBatch(
            sensor_ticks=np.array([1, 2], dtype=np.uint64),
            counters=np.array([1, 2], dtype=np.uint8),
            channels=np.zeros((4, 2)),
            received_perf_ns=100,
        )
        self.assertEqual(batch.sample_count, 2)
        self.assertEqual(batch.channel_count, 4)


class StreamParserTests(unittest.TestCase):
    def test_fragmented_and_coalesced_messages_keep_order(self):
        parser = NUSStreamParser()
        frame = data_frame()
        sync = b"SR01" + struct.pack("<HII", 7, 100, 101)

        self.assertEqual(parser.feed(frame[:80], 10), [])
        messages = parser.feed(frame[80:] + sync, 20)

        self.assertEqual(len(messages), 2)
        self.assertIsInstance(messages[0], DataFrame)
        self.assertEqual(messages[0].payload, frame)
        self.assertIsInstance(messages[1], SyncResponse)
        self.assertEqual(messages[1].sync_id, 7)
        self.assertEqual(messages[1].received_perf_ns, 20)

    def test_decoder_rejects_non_24_bit_sensor_ticks(self):
        frame = bytearray(data_frame())
        frame[6:10] = (1 << 24).to_bytes(4, "little")
        frame[10:14] = (1_572).to_bytes(4, "little")
        for channel in range(4):
            for sample in range(13):
                frame[20 + channel * 52 + sample * 4 + 3] = sample + 1

        with self.assertRaisesRegex(ValueError, "24-bit"):
            decode_data_frame(bytes(frame))


if __name__ == "__main__":
    unittest.main()
