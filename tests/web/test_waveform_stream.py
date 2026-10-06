import struct
import unittest

import numpy as np
from scipy.signal import sosfilt, sosfilt_zi

from emg_receiver.core.models import (
    AccBatch,
    ExgBatch,
    IndexedAccBatch,
    IndexedExgBatch,
)
from emg_receiver.web.waveform_stream import (
    HEADER,
    LivePreviewFilter,
    LiveWaveformEncoder,
    encode_acc_frame,
    encode_exg_frame,
)


class WaveformFrameCodecTests(unittest.TestCase):
    def test_frame_header_carries_first_sample_epoch_timestamp(self):
        frame = encode_exg_frame(
            np.array([[1.0, 2.0]]),
            channel_indices=(0,),
            sequence=3,
            sample_rate=250,
            first_sample_index=10,
            first_timestamp_ns=1_800_000_000_123_456_789,
        )

        self.assertEqual(
            HEADER.unpack_from(frame),
            (
                b"EWV1",
                1,
                0b0001,
                2,
                3,
                250,
                0,
                10,
                1_800_000_000_123_456_789,
            ),
        )

    def test_frame_bytes_scale_only_with_new_samples_and_enabled_channels(self):
        one_channel = encode_exg_frame(
            np.zeros((1, 13)),
            channel_indices=(0,),
            sequence=0,
            sample_rate=250,
            first_sample_index=0,
        )
        two_channels = encode_exg_frame(
            np.zeros((2, 13)),
            channel_indices=(0, 1),
            sequence=1,
            sample_rate=250,
            first_sample_index=13,
        )
        acc = encode_acc_frame(
            np.zeros((3, 3), dtype=np.int16),
            sequence=2,
            sample_rate=50,
            first_sample_index=0,
        )

        self.assertEqual(len(one_channel), 32 + 13 * 4)
        self.assertEqual(len(two_channels), 32 + 2 * 13 * 4)
        self.assertEqual(len(acc), 32 + 3 * 3 * 2)

    def test_exg_frame_has_fixed_header_and_channel_major_float32_payload(self):
        values = np.array([[1.25, -2.5], [3.5, 4.75]], dtype=np.float64)

        frame = encode_exg_frame(
            values,
            channel_indices=(0, 2),
            sequence=7,
            sample_rate=250,
            first_sample_index=123_456,
        )

        self.assertEqual(len(frame), 32 + 4 * 4)
        self.assertEqual(
            HEADER.unpack_from(frame),
            (b"EWV1", 1, 0b0101, 2, 7, 250, 0, 123_456, 0),
        )
        self.assertEqual(
            np.frombuffer(frame, dtype="<f4", offset=32).tolist(),
            [1.25, -2.5, 3.5, 4.75],
        )

    def test_acc_frame_has_xyz_channel_major_int16_payload(self):
        axes = np.array([[1, -2], [300, -400], [5, 6]], dtype=np.int16)

        frame = encode_acc_frame(
            axes,
            sequence=8,
            sample_rate=50,
            first_sample_index=99,
        )

        self.assertEqual(
            HEADER.unpack_from(frame),
            (b"EWV1", 2, 0, 2, 8, 50, 0, 99, 0),
        )
        self.assertEqual(
            np.frombuffer(frame, dtype="<i2", offset=32).tolist(),
            [1, -2, 300, -400, 5, 6],
        )

    def test_codec_rejects_values_that_do_not_fit_the_protocol(self):
        with self.assertRaisesRegex(ValueError, "channel"):
            encode_exg_frame(
                np.zeros((1, 2)),
                channel_indices=(4,),
                sequence=0,
                sample_rate=250,
                first_sample_index=0,
            )
        with self.assertRaisesRegex(ValueError, "shape"):
            encode_exg_frame(
                np.zeros((2, 2)),
                channel_indices=(0,),
                sequence=0,
                sample_rate=250,
                first_sample_index=0,
            )
        with self.assertRaisesRegex(ValueError, "sample count"):
            encode_acc_frame(
                np.zeros((3, 65_536), dtype=np.int16),
                sequence=0,
                sample_rate=50,
                first_sample_index=0,
            )
        with self.assertRaisesRegex(ValueError, "sequence"):
            encode_acc_frame(
                np.zeros((3, 1), dtype=np.int16),
                sequence=-1,
                sample_rate=50,
                first_sample_index=0,
            )


class LivePreviewFilterTests(unittest.TestCase):
    def test_first_batch_with_electrode_offset_has_no_connection_transient(self):
        preview_filter = LivePreviewFilter(
            sample_rate=250,
            channel_count=2,
            low_hz=0.5,
            high_hz=40,
        )
        values = np.vstack([
            np.full(250, 0.003, dtype=np.float64),
            np.full(250, -0.002, dtype=np.float64),
        ])

        filtered = preview_filter.process(values)

        np.testing.assert_allclose(filtered, 0.0, atol=1e-12)

    def test_adjacent_batches_equal_one_continuous_sos_filter_run(self):
        preview_filter = LivePreviewFilter(
            sample_rate=250,
            channel_count=2,
            low_hz=2,
            high_hz=40,
        )
        values = np.vstack([
            np.sin(np.arange(80) * 0.1),
            np.cos(np.arange(80) * 0.07),
        ])

        first = preview_filter.process(values[:, :31])
        second = preview_filter.process(values[:, 31:])
        initial_state = sosfilt_zi(preview_filter.sos)
        expected = np.vstack([
            sosfilt(
                preview_filter.sos,
                channel,
                zi=initial_state * channel[0],
            )[0]
            for channel in values
        ])

        np.testing.assert_allclose(np.hstack([first, second]), expected)

    def test_reset_clears_filter_history_and_input_is_unchanged(self):
        preview_filter = LivePreviewFilter(
            sample_rate=250,
            channel_count=1,
            low_hz=2,
            high_hz=40,
        )
        values = np.arange(20, dtype=np.float64).reshape(1, -1)
        original = values.copy()
        first = preview_filter.process(values)
        preview_filter.process(values)

        preview_filter.reset()
        after_reset = preview_filter.process(values)

        np.testing.assert_array_equal(values, original)
        np.testing.assert_allclose(after_reset, first)

    def test_reconfigure_rebuilds_coefficients_and_clears_history(self):
        preview_filter = LivePreviewFilter(
            sample_rate=250,
            channel_count=1,
            low_hz=2,
            high_hz=40,
        )
        values = np.arange(20, dtype=np.float64).reshape(1, -1)
        preview_filter.process(values)

        preview_filter.reconfigure(low_hz=10, high_hz=80)
        after_reconfigure = preview_filter.process(values)
        fresh_filter = LivePreviewFilter(
            sample_rate=250,
            channel_count=1,
            low_hz=10,
            high_hz=80,
        )

        np.testing.assert_allclose(after_reconfigure, fresh_filter.process(values))


class LiveWaveformEncoderTests(unittest.TestCase):
    @staticmethod
    def exg(index: int = 50) -> IndexedExgBatch:
        return IndexedExgBatch(
            index,
            ExgBatch(
                sensor_ticks=np.array([1, 2], dtype=np.uint64),
                counters=np.array([1, 2], dtype=np.uint8),
                channels=np.array([
                    [1.0, 2.0],
                    [11.0, 12.0],
                    [21.0, 22.0],
                    [31.0, 32.0],
                ]),
                received_perf_ns=10,
            ),
        )

    def test_session_shares_sequence_and_describes_client_buffers(self):
        encoder = LiveWaveformEncoder(
            sample_rate=250,
            acc_sample_rate=50,
            channel_indices=(0, 2),
            apply_filter=False,
            low_hz=0.5,
            high_hz=40,
            window_seconds=5,
        )
        exg = encoder.encode_exg(self.exg())
        acc = encoder.encode_acc(IndexedAccBatch(
            10,
            AccBatch(
                axes=np.array([[1], [2], [3]], dtype=np.int16),
                received_perf_ns=11,
            ),
        ))

        self.assertEqual(HEADER.unpack_from(exg)[4], 0)
        self.assertEqual(HEADER.unpack_from(acc)[4], 1)
        self.assertEqual(encoder.hello()["capacities"], {"exg": 1250, "acc": 250})
        self.assertEqual(encoder.hello()["channels"], [0, 2])

    def test_encoder_preserves_indexed_batch_source_timestamp(self):
        encoder = LiveWaveformEncoder(
            sample_rate=250,
            acc_sample_rate=50,
            channel_indices=(0,),
            apply_filter=False,
            low_hz=0.5,
            high_hz=40,
        )
        source = self.exg()
        timestamped = IndexedExgBatch(
            source.first_sample_index,
            source.batch,
            1_800_000_000_123_456_789,
        )

        frame = encoder.encode_exg(timestamped)

        self.assertEqual(
            HEADER.unpack_from(frame)[-1],
            1_800_000_000_123_456_789,
        )

    def test_session_skips_exg_when_all_channels_are_disabled(self):
        encoder = LiveWaveformEncoder(
            sample_rate=250,
            acc_sample_rate=50,
            channel_indices=(),
            apply_filter=False,
            low_hz=0.5,
            high_hz=40,
        )

        self.assertIsNone(encoder.encode_exg(self.exg()))

    def test_sequence_wraps_as_uint32(self):
        encoder = LiveWaveformEncoder(
            sample_rate=250,
            acc_sample_rate=50,
            channel_indices=(0,),
            apply_filter=False,
            low_hz=0.5,
            high_hz=40,
        )
        encoder.sequence = 0xFFFFFFFF

        first = encoder.encode_exg(self.exg())
        second = encoder.encode_exg(self.exg(52))

        self.assertEqual(HEADER.unpack_from(first)[4], 0xFFFFFFFF)
        self.assertEqual(HEADER.unpack_from(second)[4], 0)


if __name__ == "__main__":
    unittest.main()
