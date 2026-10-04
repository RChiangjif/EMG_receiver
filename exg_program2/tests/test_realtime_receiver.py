import sys
import asyncio
import csv
import json
import signal
import struct
import threading
import tempfile
import unittest
from pathlib import Path
from datetime import datetime
from queue import Queue
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import realtime_exg_custom_sync as receiver
from time_sync import ClockFit, SyncObservation


class FakeLine:
    def __init__(self):
        self.x = None
        self.y = None

    def set_data(self, x, y):
        self.x = x
        self.y = y


class FakeMarker:
    def __init__(self):
        self.x = None
        self.visible = False

    def set_xdata(self, x):
        self.x = list(x)

    def set_visible(self, visible):
        self.visible = visible


class RealtimePlotTests(unittest.TestCase):
    def test_default_receiver_configuration_enables_only_channel_one(self):
        self.assertTrue(receiver.CH1_ENABLED)
        self.assertFalse(receiver.CH2_ENABLED)
        self.assertFalse(receiver.CH3_ENABLED)
        self.assertFalse(receiver.CH4_ENABLED)
        self.assertEqual(receiver.available_ch_list, [(0, "CH1")])

    def test_next_session_filename_skips_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "session01.csv").touch()
            (output / "session02_recordingTime.txt").touch()

            self.assertEqual(receiver.next_session_filename(output), "session03")
            self.assertTrue(
                receiver.recording_output_exists(output, "session01")
            )

    def test_session_directory_uses_date_and_incrementing_number(self):
        with tempfile.TemporaryDirectory() as directory:
            now = datetime(2026, 10, 4, 12, 0, 0)

            first = receiver.create_session_directory(directory, now)
            second = receiver.create_session_directory(directory, now)

            self.assertEqual(first.name, "261004_1")
            self.assertEqual(second.name, "261004_2")

    def test_start_refuses_to_record_without_initial_clock_sync(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.protocol_ready = True
        sensor.clock_sync_ready = False
        sensor.client = object()
        sensor.recording_state = "ready"
        sensor.status_label = Mock()

        sensor.start_recording()

        self.assertEqual(sensor.recording_state, "ready")
        sensor.status_label.config.assert_called_once_with(
            text="Waiting for synchronized device clock",
            fg="#B00020",
        )

    def test_start_refuses_to_record_before_ten_second_calibration(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.protocol_ready = True
        sensor.clock_sync_ready = True
        sensor.filter_ready_sample_index = None
        sensor.client = object()
        sensor.recording_state = "ready"
        sensor.status_label = Mock()

        sensor.start_recording()

        self.assertEqual(sensor.recording_state, "ready")
        sensor.status_label.config.assert_called_once_with(
            text="Waiting for 10-second waveform/time calibration",
            fg="#8B6508",
        )

    def test_start_and_stop_immediately_toggle_csv_recording_and_markers(self):
        with tempfile.TemporaryDirectory() as directory:
            sensor = receiver.BLESensor.__new__(receiver.BLESensor)
            sensor.protocol_ready = True
            sensor.clock_sync_ready = True
            sensor.filter_ready_sample_index = 2_500
            sensor.client = object()
            sensor.recording_state = "ready"
            sensor.sync_config = SimpleNamespace(
                sensor_tick_hz=32_768,
                lowest_rtt_fraction=1.0,
            )
            sensor.ble_loop = None
            sensor.background_future = None
            sensor.epoch_anchor = (1_000_000_000, 500_000_000)
            sensor.observations = [SyncObservation(
                sync_id=1,
                p1=499_000_000,
                m2=10_000,
                m3=10_000,
                p4=501_000_000,
                burst_id=0,
            )]
            sensor.save_path_var = Mock(get=Mock(return_value=directory))
            sensor.filename_var = Mock(
                get=Mock(return_value="session01"),
                set=Mock(),
            )
            sensor.record_button = Mock()
            sensor.status_label = Mock()
            sensor.capture_lock = threading.Lock()
            sensor.capture_active = False
            sensor.data_queue = Queue()
            sensor.recorder = receiver.RecordingSession([(0, "CH1")])
            sensor.exg_buf = [np.zeros(receiver.WIN_EXG) for _ in range(4)]
            original_buffers = list(sensor.exg_buf)
            sensor.exg_samples_received = 0
            sensor.total_exg_samples_received = 0
            sensor.recording_marker_indices = {"start": None, "stop": None}
            sensor.filter_ready_sample_index = receiver.WIN_EXG
            start_marker = FakeMarker()
            stop_marker = FakeMarker()
            sensor.recording_marker_lines = {
                "start": [start_marker],
                "stop": [stop_marker],
            }
            sensor.filter_ready_marker_lines = []
            sensor.canvas = SimpleNamespace(draw_idle=Mock())
            sensor.close_after_stop = False

            sensor.start_recording()

            self.assertEqual(sensor.recording_state, "recording")
            self.assertTrue(sensor.capture_active)
            self.assertTrue(sensor.recorder.is_active)
            self.assertEqual(sensor.recording_marker_indices["start"], 0)
            self.assertTrue(start_marker.visible)
            self.assertFalse(stop_marker.visible)
            self.assertTrue(all(
                before is after
                for before, after in zip(original_buffers, sensor.exg_buf)
            ))

            sensor.stop_recording()

            self.assertEqual(sensor.recording_state, "ready")
            self.assertFalse(sensor.capture_active)
            self.assertFalse(sensor.recorder.is_active)
            self.assertEqual(sensor.recording_marker_indices["stop"], 0)
            self.assertTrue(stop_marker.visible)
            session_directories = list(Path(directory).iterdir())
            self.assertEqual(len(session_directories), 1)
            session_directory = session_directories[0]
            self.assertTrue((session_directory / "exg.csv").exists())
            self.assertTrue(
                (session_directory / "exg_recordingTime.txt").exists()
            )
            with (session_directory / "session.json").open(
                encoding="utf-8"
            ) as state_file:
                session_state = json.load(state_file)
            self.assertEqual(session_state["state"], "stopped")
            self.assertIsNotNone(session_state["stop_epoch_ns"])

    def test_recording_session_maps_ticks_with_fitted_clock_rate(self):
        with tempfile.TemporaryDirectory() as directory:
            session = receiver.RecordingSession([(0, "CH1")])
            csv_path = session.start(directory, "session01")
            session.write_exg_packet(
                [np.array([1.0, 2.0])],
                (1_000, 26_000),
            )
            fit = ClockFit(
                ns_per_tick=40_000,
                tick_origin=1_000,
                pc_origin_ns=5_000_000,
                accepted_count=8,
            )
            session.stop(
                fit=fit,
                epoch_anchor=(1_000_000_000, 5_000_000),
            )

            with csv_path.open(newline="", encoding="utf-8") as csv_file:
                rows = list(csv.reader(csv_file))

            self.assertEqual(rows[0], ["sample_timestamp_ns", "CH1"])
            self.assertEqual(rows[1][0], "1000000000")
            self.assertEqual(rows[2][0], "2000000000")
            timing = session.timing_path.read_text(encoding="utf-8")
            self.assertIn("Clock sync: SY01/SR01", timing)
            self.assertIn("Accepted exchanges: 8", timing)

    def test_start_and_stop_markers_move_with_the_rolling_plot(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        start_marker = FakeMarker()
        stop_marker = FakeMarker()
        filter_ready_marker = FakeMarker()
        sensor.recording_marker_indices = {"start": 100, "stop": 350}
        sensor.filter_ready_sample_index = 200
        sensor.recording_marker_lines = {
            "start": [start_marker],
            "stop": [stop_marker],
        }
        sensor.filter_ready_marker_lines = [filter_ready_marker]
        sensor.total_exg_samples_received = 600

        sensor._update_recording_markers()

        self.assertEqual(start_marker.x, [-2.0, -2.0])
        self.assertEqual(stop_marker.x, [-1.0, -1.0])
        self.assertEqual(filter_ready_marker.x, [-1.6, -1.6])
        self.assertTrue(start_marker.visible)
        self.assertTrue(stop_marker.visible)
        self.assertTrue(filter_ready_marker.visible)

        sensor.total_exg_samples_received = 1_700
        sensor._update_recording_markers()

        self.assertFalse(start_marker.visible)
        self.assertFalse(stop_marker.visible)
        self.assertFalse(filter_ready_marker.visible)

    def test_filter_ready_marker_is_set_when_initial_buffer_becomes_full(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.recorder = SimpleNamespace(is_active=False)
        sensor.exg_buf = [np.zeros(receiver.WIN_EXG) for _ in range(4)]
        sensor.exg_samples_received = receiver.WIN_EXG - 1
        sensor.total_exg_samples_received = receiver.WIN_EXG - 1
        sensor.filter_ready_sample_index = None
        sensor.enabled_exg_channels = list(range(4))
        exg = [np.array([float(channel)]) for channel in range(4)]

        sensor._consume_packet(exg, (123,), False)

        self.assertEqual(
            sensor.filter_ready_sample_index,
            receiver.WIN_EXG,
        )

    def test_live_preview_updates_without_recording(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.data_queue = Queue()
        exg = [np.arange(13, dtype=float) + channel for channel in range(4)]
        sensor.data_queue.put((exg, tuple(range(13)), False))
        sensor.exg_buf = [np.zeros(receiver.WIN_EXG) for _ in range(4)]
        sensor.exg_samples_received = 0
        sensor.total_exg_samples_received = 0
        sensor.enabled_exg_channels = list(range(4))
        sensor.exg_lines = {channel: FakeLine() for channel in range(4)}
        sensor.recording_marker_indices = {"start": None, "stop": None}
        sensor.recording_marker_lines = {"start": [], "stop": []}
        sensor.filter_ready_sample_index = None
        sensor.filter_ready_marker_lines = []
        sensor.recorder = SimpleNamespace(is_active=False)
        sensor._write_raw_exg = Mock()
        sensor.canvas = SimpleNamespace(draw_idle=Mock())
        sensor.exit_flag = True

        sensor.update_plot()

        self.assertEqual(sensor.exg_samples_received, 13)
        np.testing.assert_array_equal(sensor.exg_buf[0][-13:], exg[0])
        self.assertIsNotNone(sensor.exg_lines[0].y)
        sensor._write_raw_exg.assert_not_called()
        sensor.canvas.draw_idle.assert_called_once_with()

    def test_monitor_window_opens_only_after_compatible_stream(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.recording_state = "ready"
        sensor.client = object()
        sensor.protocol_ready = True
        sensor.clock_sync_ready = False
        sensor.filter_ready_sample_index = None
        sensor.window_visible = False
        sensor.root = Mock()
        sensor.record_button = Mock()
        sensor.status_label = Mock()

        sensor._stream_ready()

        sensor.root.deiconify.assert_called_once_with()
        sensor.root.lift.assert_called_once_with()
        self.assertTrue(sensor.window_visible)
        sensor.record_button.config.assert_called_once_with(state=receiver.tk.DISABLED)

        sensor.clock_sync_ready = True
        sensor._clock_sync_ready()

        sensor.record_button.config.assert_called_with(state=receiver.tk.DISABLED)

        sensor.filter_ready_sample_index = receiver.WIN_EXG
        sensor._filter_calibration_ready()

        sensor.record_button.config.assert_called_with(state=receiver.tk.NORMAL)

    def test_first_sigint_schedules_nonblocking_shutdown(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.shutdown_requested = False
        sensor.exit_flag = False
        sensor.root = Mock()

        sensor._signal_shutdown(signal.SIGINT, None)

        self.assertTrue(sensor.shutdown_requested)
        self.assertTrue(sensor.exit_flag)
        sensor.root.after.assert_called_once_with(
            0,
            sensor._finish_signal_shutdown,
        )

    def test_signal_cleanup_does_not_wait_for_bluez(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.capture_lock = threading.Lock()
        sensor.capture_active = True
        sensor.recording_state = "ready"
        sensor.recorder = SimpleNamespace(is_active=False)
        sensor._request_ble_disconnect = Mock()
        sensor.root = Mock()

        sensor._finish_signal_shutdown()

        self.assertFalse(sensor.capture_active)
        sensor._request_ble_disconnect.assert_called_once_with(wait=False)
        sensor.root.quit.assert_called_once_with()
        sensor.root.destroy.assert_called_once_with()

    def test_signal_cleanup_skips_final_ble_clock_burst(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.capture_lock = threading.Lock()
        sensor.capture_active = True
        sensor.recording_state = "recording"
        sensor.stop_recording = Mock()
        sensor.recorder = SimpleNamespace(is_active=False)
        sensor._request_ble_disconnect = Mock()
        sensor.root = Mock()

        sensor._finish_signal_shutdown()

        sensor.stop_recording.assert_called_once_with(final_sync=False)


class DeviceSelectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_configured_device_is_selected_automatically(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.exit_flag = False
        sensor._ui = Mock()
        device = SimpleNamespace(name=None, address="ED:19:34:DA:40:82")
        advertisement = SimpleNamespace(
            local_name=receiver.BLE_DEVICE_NAME,
            rssi=-42,
        )
        discovered = {device.address: (device, advertisement)}

        with patch.object(
            receiver.BleakScanner,
            "discover",
            new=AsyncMock(return_value=discovered),
        ):
            await sensor.scan_and_select_device()

        self.assertEqual(sensor.device_name, receiver.BLE_DEVICE_NAME)
        self.assertEqual(sensor.device_address, device.address)


class SyncRuntimeTests(unittest.IsolatedAsyncioTestCase):
    def test_sync_tick_unwrap_tolerates_newer_data_frame_processed_first(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.tick_unwrapper = receiver.TickUnwrapper(32_768)
        sensor.tick_unwrapper.latest = 10_100
        sensor.tick_unwrapper.latest_host_ns = 2_000_000

        m2, m3 = sensor._unwrap_sync_response_ticks(
            m2_raw=10_000,
            m3_raw=10_004,
            response_perf_ns=1_900_000,
        )

        self.assertEqual((m2, m3), (10_000, 10_004))
        self.assertEqual(sensor.tick_unwrapper.latest, 10_100)

    async def test_sync_exchange_correlates_sr01_and_unwraps_device_ticks(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.ble_loop = asyncio.get_running_loop()
        sensor.next_sync_id = 7
        sensor.pending_sync = {}
        sensor.tick_unwrapper = receiver.TickUnwrapper(32_768)
        sensor.sync_config = SimpleNamespace(response_timeout_ms=100)
        sensor.capture_lock = threading.Lock()
        sensor.stream_parser = receiver.NUSStreamParser()
        sensor.data_queue = Queue()
        sensor.exit_flag = False

        class ReplyingClient:
            async def write_gatt_char(client_self, _uuid, request, response=False):
                sync_id = int.from_bytes(request[4:6], "little")
                reply = b"SR01" + struct.pack("<HII", sync_id, 10_000, 10_004)
                sensor.notify_handler(None, reply)

        sensor.client = ReplyingClient()

        observation = await sensor._one_exchange(burst_id=3)

        self.assertEqual(observation.sync_id, 7)
        self.assertEqual((observation.m2, observation.m3), (10_000, 10_004))
        self.assertEqual(observation.burst_id, 3)
        self.assertLess(observation.p1, observation.p4)

    async def test_initial_sync_unlocks_recording_after_minimum_accepted_exchanges(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.client = object()
        sensor.protocol_ready = True
        sensor.clock_sync_ready = False
        sensor.filter_ready_sample_index = receiver.WIN_EXG
        sensor.recording_state = "ready"
        sensor.next_burst_id = 0
        sensor.observations = []
        sensor.sync_config = SimpleNamespace(
            initial_exchanges=24,
            minimum_initial_accepted=6,
            lowest_rtt_fraction=0.25,
            sensor_tick_hz=32_768,
        )
        sensor.record_button = Mock()
        sensor.status_label = Mock()
        sensor._ui = lambda callback, *args: callback(*args)
        observations = []
        for sync_id in range(24):
            tick = 100_000 + sync_id * 128
            midpoint = 5_000_000_000 + sync_id * 3_906_250
            observations.append(SyncObservation(
                sync_id=sync_id,
                p1=midpoint - 1_000_000,
                m2=tick,
                m3=tick,
                p4=midpoint + 1_000_000,
                burst_id=0,
            ))
        sensor.run_sync_burst = AsyncMock(return_value=observations)

        fit = await sensor._establish_initial_sync(sensor.client)

        self.assertTrue(sensor.clock_sync_ready)
        self.assertEqual(fit.accepted_count, 6)
        self.assertEqual(sensor.observations, observations)
        self.assertIsNotNone(sensor.epoch_anchor)
        sensor.record_button.config.assert_called_with(state=receiver.tk.NORMAL)

    async def test_background_sync_adds_new_burst_to_recording_fit(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.client = object()
        sensor.recording_state = "recording"
        sensor.next_burst_id = 4
        sensor.observations = []
        sensor.sync_config = SimpleNamespace(
            background_interval_s=0,
            background_exchanges=3,
        )
        background = [SyncObservation(
            sync_id=20,
            p1=1_000_000_000,
            m2=32_768,
            m3=32_768,
            p4=1_002_000_000,
            burst_id=4,
        )]

        async def one_burst(*_args, **_kwargs):
            sensor.recording_state = "ready"
            return background

        sensor.run_sync_burst = one_burst

        await sensor._background_sync_loop()

        self.assertEqual(sensor.observations, background)
        self.assertEqual(sensor.next_burst_id, 5)

    async def test_warmup_sync_uses_calibration_window_before_start(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.client = object()
        client = sensor.client
        sensor.recording_state = "ready"
        sensor.filter_ready_sample_index = None
        sensor.next_burst_id = 2
        sensor.observations = []
        sensor.sync_config = SimpleNamespace(
            background_interval_s=0,
            background_exchanges=3,
        )
        warmup = [SyncObservation(
            sync_id=12,
            p1=5_000_000_000,
            m2=163_840,
            m3=163_840,
            p4=5_002_000_000,
            burst_id=2,
        )]

        async def one_burst(*_args, **_kwargs):
            sensor.filter_ready_sample_index = receiver.WIN_EXG
            return warmup

        sensor.run_sync_burst = one_burst

        await sensor._warmup_sync_loop(client)

        self.assertEqual(sensor.observations, warmup)
        self.assertEqual(sensor.next_burst_id, 3)

    async def test_final_sync_adds_endpoint_observations_before_finalizing_csv(self):
        sensor = receiver.BLESensor.__new__(receiver.BLESensor)
        sensor.client = object()
        sensor.clock_sync_ready = True
        sensor.next_burst_id = 9
        sensor.observations = []
        sensor.sync_config = SimpleNamespace(final_exchanges=10)
        final_observation = SyncObservation(
            sync_id=30,
            p1=60_000_000_000,
            m2=1_966_080,
            m3=1_966_080,
            p4=60_002_000_000,
            burst_id=9,
        )
        sensor.run_sync_burst = AsyncMock(return_value=[final_observation])
        finalized = []
        sensor._finish_stop = lambda stop_time, state_error: finalized.append(
            (stop_time, state_error)
        )
        sensor._ui = lambda callback, *args: callback(*args)
        stop_time = datetime(2026, 10, 4, 17, 31, 8)

        await sensor._final_sync(stop_time, None)

        self.assertEqual(sensor.observations, [final_observation])
        self.assertEqual(sensor.next_burst_id, 10)
        self.assertEqual(finalized, [(stop_time, None)])


if __name__ == "__main__":
    unittest.main()
