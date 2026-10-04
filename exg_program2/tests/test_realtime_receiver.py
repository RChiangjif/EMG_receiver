import sys
import csv
import json
import signal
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

    def test_start_and_stop_immediately_toggle_csv_recording_and_markers(self):
        with tempfile.TemporaryDirectory() as directory:
            sensor = receiver.BLESensor.__new__(receiver.BLESensor)
            sensor.protocol_ready = True
            sensor.client = object()
            sensor.recording_state = "ready"
            sensor.sync_config = SimpleNamespace(sensor_tick_hz=32_768)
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
            sensor.filter_ready_sample_index = None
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

    def test_recording_session_writes_nominal_timestamps_as_samples_arrive(self):
        with tempfile.TemporaryDirectory() as directory:
            session = receiver.RecordingSession([(0, "CH1")])
            csv_path = session.start(directory, "session01")
            session.start_epoch_ns = 1_000_000_000
            session.write_exg_packet(
                [np.array([1.0, 2.0])],
                (1_000, 33_768),
                sensor_tick_hz=32_768,
            )
            session.stop(sensor_tick_hz=32_768)

            with csv_path.open(newline="", encoding="utf-8") as csv_file:
                rows = list(csv.reader(csv_file))

            self.assertEqual(rows[0], ["sample_timestamp_ns", "CH1"])
            self.assertEqual(rows[1][0], "1000000000")
            self.assertEqual(rows[2][0], "2000000000")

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
        sensor.window_visible = False
        sensor.root = Mock()
        sensor.record_button = Mock()
        sensor.status_label = Mock()

        sensor._stream_ready()

        sensor.root.deiconify.assert_called_once_with()
        sensor.root.lift.assert_called_once_with()
        self.assertTrue(sensor.window_visible)
        sensor.record_button.config.assert_called_once_with(state=receiver.tk.NORMAL)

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


if __name__ == "__main__":
    unittest.main()
