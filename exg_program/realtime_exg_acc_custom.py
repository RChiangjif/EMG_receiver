import sys

# Tkinter uses a single-threaded apartment on Windows.  Bleak's WinRT helper
# is Windows-only, so importing it on Linux/WSL fails before Bleak can select
# its native BlueZ backend.
if sys.platform == "win32":
    sys.coinit_flags = 0
    from bleak.backends.winrt.util import allow_sta

    allow_sta()

import asyncio
import csv
import re
from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
import numpy as np
import queue
import signal
import threading
import tkinter as tk
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from datetime import datetime
from pathlib import Path
from scipy.signal import butter, filtfilt

# =====================================================
# Constants
# =====================================================
PACKET_LEN = 232

FS_EXG = 250
FS_ACC = 50
WIN_SEC = 10
WIN_EXG = FS_EXG * WIN_SEC      # 2500
WIN_ACC = FS_ACC * WIN_SEC      # 500

# The fourth byte attached to each EXG value is a firmware sample counter.  It
# is documented by the original decoder as running from 0 through 250.
SAMPLE_ID_MODULUS = 250

EXG_YLIM = (-4.5e-4, 4.5e-4)
ACC_YLIM = (-2000, 2000)

BAT = False

# Keep recordings separate from the application source files.  Resolve this
# relative to the script so the destination is stable regardless of where the
# program is launched from.
DEFAULT_DATA_DIRECTORY = Path(__file__).resolve().parent / "data"

# =====================================================
# Developer plot settings
# =====================================================
# EXG channel indices are zero-based (0-3). The label is shown on the Y axis.
available_ch_list = [(0, "CH1"), (1, "CH2"),(2, "CH3"), (3, "CH4")]

# Set to True to add one subplot containing ACC_X, ACC_Y, and ACC_Z.
enable_acc = True

# BLE device to connect to automatically. Match the advertised device name.
BLE_DEVICE_NAME = "EXG_34DA4082"
BLE_SCAN_TIMEOUT = 8
BLE_RETRY_DELAY = 2


def build_plot_specs(available_channels, acc_enabled):
    """Validate the developer settings and describe the requested plots."""
    if not isinstance(available_channels, (list, tuple)):
        raise ValueError("available_ch_list must be a list of (channel_index, label) pairs")
    if not isinstance(acc_enabled, bool):
        raise ValueError("enable_acc must be True or False")

    specs = []
    seen_channels = set()
    seen_labels = set()

    for channel in available_channels:
        if not isinstance(channel, (list, tuple)) or len(channel) != 2:
            raise ValueError(
                "Each available_ch_list item must be a (channel_index, label) pair"
            )

        channel_index, label = channel
        if isinstance(channel_index, bool) or not isinstance(channel_index, int):
            raise ValueError("EXG channel indices must be integers from 0 to 3")
        if channel_index < 0 or channel_index >= 4:
            raise ValueError("EXG channel indices must be integers from 0 to 3")
        if channel_index in seen_channels:
            raise ValueError(f"EXG channel index {channel_index} is configured more than once")
        if not isinstance(label, str) or not label.strip():
            raise ValueError("EXG channel labels must be non-empty strings")

        normalized_label = label.strip()
        label_key = normalized_label.casefold()
        if label_key in seen_labels:
            raise ValueError(f"EXG channel label {normalized_label!r} is configured more than once")

        seen_channels.add(channel_index)
        seen_labels.add(label_key)
        specs.append(("exg", channel_index, normalized_label))

    if acc_enabled:
        specs.append(("acc", None, "ACC"))

    if not specs:
        raise ValueError("Enable ACC or configure at least one EXG channel")

    return specs


class RecordingResult:
    def __init__(self, csv_path, timing_path, sample_count):
        self.csv_path = csv_path
        self.timing_path = timing_path
        self.sample_count = sample_count


def next_session_filename(save_directory):
    """Return the next unused sessionNN filename in the save directory."""
    directory = Path(str(save_directory).strip()).expanduser()
    used_ids = []
    if directory.is_dir():
        pattern = re.compile(r"^session(\d+)(?:\.csv|_recordingTime\.txt)$", re.IGNORECASE)
        for path in directory.iterdir():
            match = pattern.match(path.name)
            if match:
                used_ids.append(int(match.group(1)))

    session_id = max(used_ids, default=0) + 1
    return f"session{session_id:02d}"


class RecordingSession:
    """Write decoded, unfiltered EXG samples with an ID-derived time axis."""

    def __init__(self, available_channels):
        specs = build_plot_specs(available_channels, True)
        self.channels = [
            (channel_index, label)
            for plot_type, channel_index, label in specs
            if plot_type == "exg"
        ]
        self.is_active = False
        self.sample_count = 0
        self.csv_path = None
        self.timing_path = None
        self.start_time = None
        self.csv_finalized = False
        self._last_sample_id = None
        self._unwrapped_sample_index = 0
        self._file = None
        self._writer = None

    def start(self, save_directory, csv_filename, start_time=None):
        if self.is_active:
            raise RuntimeError("A recording is already active")
        if not self.channels:
            raise ValueError("Configure at least one EXG channel before recording")

        directory_text = str(save_directory).strip()
        filename = str(csv_filename).strip()
        if not directory_text:
            raise ValueError("Save folder is required")
        if not filename:
            raise ValueError("CSV filename is required")
        if Path(filename).name != filename:
            raise ValueError("CSV filename must not contain a folder path")
        if filename.lower().endswith(".csv"):
            normalized_filename = filename
        else:
            normalized_filename = f"{filename}.csv"

        save_directory = Path(directory_text).expanduser()
        save_directory.mkdir(parents=True, exist_ok=True)
        self.csv_path = save_directory / normalized_filename
        self.timing_path = save_directory / (
            f"{self.csv_path.stem}_recordingTime.txt"
        )

        for output_path in (self.csv_path, self.timing_path):
            if output_path.exists():
                raise FileExistsError(f"Recording output already exists: {output_path}")

        self._file = self.csv_path.open("x", newline="", encoding="utf-8")
        try:
            self._writer = csv.writer(self._file)
            self._writer.writerow([
                "time_s",
                "sample_id",
                *[label for _, label in self.channels],
            ])
            self._file.flush()
        except (OSError, ValueError):
            incomplete_path = self.csv_path
            self.abort()
            try:
                incomplete_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        self.start_time = start_time or datetime.now()
        self.sample_count = 0
        self.csv_finalized = False
        self._last_sample_id = None
        self._unwrapped_sample_index = 0
        self.is_active = True
        return self.csv_path

    def write_exg_packet(self, exg, sample_ids):
        if not self.is_active:
            raise RuntimeError("Cannot write samples without an active recording")

        selected = [exg[channel_index] for channel_index, _ in self.channels]
        packet_length = len(selected[0])
        if any(len(channel_samples) != packet_length for channel_samples in selected):
            raise ValueError("All EXG channels in a packet must have the same sample count")
        if len(sample_ids) != packet_length:
            raise ValueError("EXG samples and sample IDs must have the same length")

        for sample_index in range(packet_length):
            raw_sample_id = int(sample_ids[sample_index])
            if self._last_sample_id is not None:
                self._unwrapped_sample_index += (
                    raw_sample_id - self._last_sample_id
                ) % SAMPLE_ID_MODULUS

            time_s = self._unwrapped_sample_index / FS_EXG
            self._writer.writerow(
                [
                    f"{time_s:.6f}",
                    raw_sample_id,
                    *[
                        channel_samples[sample_index]
                        for channel_samples in selected
                    ],
                ]
            )
            self._last_sample_id = raw_sample_id

        self.sample_count += packet_length
        self._file.flush()

    def stop(self, stop_time=None):
        if not self.is_active:
            raise RuntimeError("No recording is active")

        stop_time = stop_time or datetime.now()
        csv_error = None
        try:
            self._file.flush()
        except (OSError, ValueError) as exc:
            csv_error = exc
        try:
            self._file.close()
        except (OSError, ValueError) as exc:
            if csv_error is None:
                csv_error = exc
        finally:
            self.is_active = False
            self._file = None
            self._writer = None

        if csv_error is not None:
            raise csv_error
        self.csv_finalized = True

        timing_text = "\n".join([
            f"Sample length: {self.sample_count}",
            f"Sample rate: {FS_EXG} Hz",
            f"Start time: {self.start_time.isoformat(timespec='microseconds')}",
            f"Stop time: {stop_time.isoformat(timespec='microseconds')}",
        ])
        with self.timing_path.open("x", encoding="utf-8") as timing_file:
            timing_file.write(f"{timing_text}\n")

        return RecordingResult(self.csv_path, self.timing_path, self.sample_count)

    def abort(self):
        """Close an incomplete recording after an unrecoverable write error."""
        try:
            if self._file is not None and not self._file.closed:
                self._file.close()
        except (OSError, ValueError):
            pass
        finally:
            self.is_active = False
            self._file = None
            self._writer = None

# =====================================================
# Filter
# =====================================================
def butter_bandpass(low, high, fs, order=4):
    nyq = 0.5 * fs
    return butter(order, [low / nyq, high / nyq], btype="band")

def ecg_bandpass(x, fs):
    b, a = butter_bandpass(0.5, 40.0, fs)
    return filtfilt(b, a, x)

# =====================================================
# Decoder
# =====================================================
def decode_232_packet(packet: np.ndarray, gain: int = 24):
    if len(packet) != 232:
        return None
    if BAT:
        if not (packet[1] == 222 and packet[-2] == 239 and packet[-1] == 190):
            print('[ERROR] wrong packet in BAT mode!')
            return None
    else:
        if not (packet[1] == 222 and packet[-4] == 239 and packet[-3] == 190):
            print('[ERROR] wrong packet in normal mode!')
            return None

    offset = 2

    acc_x = np.frombuffer(packet[offset:offset + 6], "<i2"); offset += 6
    acc_y = np.frombuffer(packet[offset:offset + 6], "<i2"); offset += 6
    acc_z = np.frombuffer(packet[offset:offset + 6], "<i2"); offset += 6

    exg = []
    sample_ids = None
    for _ in range(4):
        ch_bytes = packet[offset:offset + 13 * 4]
        offset += 13 * 4
        ch_bytes = np.reshape(ch_bytes, (13, 4)).astype(np.int32)

        channel_sample_ids = ch_bytes[:, 3].astype(np.uint8)
        if sample_ids is None:
            sample_ids = channel_sample_ids
        elif not np.array_equal(sample_ids, channel_sample_ids):
            print('[ERROR] EXG channel sample IDs do not match!')
            return None

        v = (
            ch_bytes[:, 2] * (16 ** 4)
            + ch_bytes[:, 1] * (16 ** 2)
            + ch_bytes[:, 0]
        )
        # ch_bytes[:, 3] is the 1~250 sample counter. It lets the recorder
        # preserve a time gap when BLE samples are lost.
        v = v.astype(np.int64)
        v[v >= (16 ** 6) // 2] -= (16 ** 6)

        exg.append(v * 4.5 / gain / (2 ** 23))

    return acc_x, acc_y, acc_z, exg, sample_ids

# =====================================================
# BLE + GUI
# =====================================================
class BLESensor:
    RX_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
    TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

    def __init__(self):
        self.plot_specs = build_plot_specs(available_ch_list, enable_acc)
        self.recorder = RecordingSession(available_ch_list)
        self.capture_lock = threading.Lock()
        self.capture_active = False
        self.exit_flag = False
        self.ble_connected = False
        self.window_visible = False
        self.ble_thread = None
        self.ble_loop = None
        self.ble_main_task = None
        self.raw_buffer = bytearray()
        self.data_queue = queue.Queue()
        self.status_queue = queue.Queue()

        self.exg_buf = [np.zeros(WIN_EXG) for _ in range(4)]
        self.acc_buf = np.zeros((3, WIN_ACC))
        self.exg_samples_received = 0

        self.root = tk.Tk()
        self.root.title("BLE EXG + ACC Monitor (10s window)")
        self.root.withdraw()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        controls = tk.Frame(self.root, padx=8, pady=6)
        controls.pack(side=tk.TOP, fill=tk.X)

        tk.Label(controls, text="Save folder:").grid(row=0, column=0, sticky="w")
        self.save_path_var = tk.StringVar(value=str(DEFAULT_DATA_DIRECTORY))
        tk.Entry(controls, textvariable=self.save_path_var, width=50).grid(
            row=0, column=1, padx=(6, 12), sticky="ew"
        )

        tk.Label(controls, text="File name:").grid(row=0, column=2, sticky="w")
        self.filename_var = tk.StringVar(value="session01")
        tk.Entry(controls, textvariable=self.filename_var, width=22).grid(
            row=0, column=3, padx=(6, 12), sticky="ew"
        )

        self.record_button = tk.Button(
            controls,
            text="Start",
            width=10,
            command=self.toggle_recording,
        )
        self.record_button.grid(row=0, column=4)
        controls.columnconfigure(1, weight=1)

        plot_count = len(self.plot_specs)
        self.fig, axes_grid = plt.subplots(
            plot_count,
            1,
            figsize=(10, max(4, plot_count * 3)),
            sharex=True,
            squeeze=False,
        )
        self.axes = axes_grid[:, 0]

        self.exg_lines = {}
        self.acc_lines = []

        for ax, (plot_type, channel_index, label) in zip(self.axes, self.plot_specs):
            if plot_type == "exg":
                ax.set_ylabel(label)
                ax.set_ylim(EXG_YLIM)
                line, = ax.plot([], [], lw=1.2, color="#00FFAA")
                self.exg_lines[channel_index] = line
            else:
                ax.set_ylabel("ACC (LSB)")
                ax.set_ylim(ACC_YLIM)
                for acc_label, color in zip(
                    ["ACC_X", "ACC_Y", "ACC_Z"],
                    ["#FF6B6B", "#00FFAA", "#4D96FF"],
                ):
                    line, = ax.plot([], [], lw=1.0, label=acc_label, color=color)
                    self.acc_lines.append(line)
                ax.legend(loc="upper right")

            ax.set_facecolor("#111111")
            ax.grid(color="#444444", linestyle="--", linewidth=0.5)

        self.axes[-1].set_xlim(-WIN_SEC // 2, 0)

        self.axes[-1].set_xlabel("Time (sec)")

        self.fig.tight_layout()

        self.status_label = tk.Label(
            self.root,
            text="Ready",
            anchor="w",
            padx=8,
            pady=5,
        )
        self.status_label.pack(side=tk.BOTTOM, fill=tk.X)

        self.canvas = FigureCanvasTkAgg(self.fig, master=self.root)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        self.after_id = self.root.after(40, self.update_plot)

    # =================================================
    def toggle_recording(self):
        if self.recorder.is_active:
            self.stop_recording()
        else:
            self.start_recording()

    def start_recording(self, start_time=None):
        filename = next_session_filename(self.save_path_var.get())
        self.filename_var.set(filename)
        try:
            csv_path = self.recorder.start(
                self.save_path_var.get(),
                filename,
                start_time,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self.status_label.config(text=f"Cannot start: {exc}", fg="#B00020")
            return

        self.exg_buf = [np.zeros(WIN_EXG) for _ in range(4)]
        self.acc_buf = np.zeros((3, WIN_ACC))
        self.exg_samples_received = 0
        for line in self.exg_lines.values():
            line.set_data([], [])
        for line in self.acc_lines:
            line.set_data([], [])
        self.canvas.draw_idle()

        with self.capture_lock:
            self.raw_buffer.clear()
            while True:
                try:
                    self.data_queue.get_nowait()
                except queue.Empty:
                    break
            self.capture_active = True
        self.record_button.config(text="Stop")
        self.status_label.config(text=f"Recording to {csv_path}", fg="#006400")

    def stop_recording(self, stop_time=None):
        with self.capture_lock:
            self.capture_active = False

        while True:
            try:
                _, _, _, exg, sample_ids = self.data_queue.get_nowait()
            except queue.Empty:
                break
            if not self._write_raw_exg(exg, sample_ids):
                return

        try:
            result = self.recorder.stop(stop_time)
        except (OSError, ValueError) as exc:
            if not self.recorder.is_active:
                self.record_button.config(text="Start")
                if self.recorder.csv_finalized:
                    message = (
                        f"CSV saved to {self.recorder.csv_path}, "
                        f"but timing file failed: {exc}"
                    )
                else:
                    message = (
                        f"Recording stopped before CSV could be finalized at "
                        f"{self.recorder.csv_path}: {exc}"
                    )
                self.status_label.config(text=message, fg="#B00020")
            else:
                self.status_label.config(text=f"Cannot stop cleanly: {exc}", fg="#B00020")
            return
        except RuntimeError as exc:
            self.status_label.config(text=f"Cannot stop cleanly: {exc}", fg="#B00020")
            return

        self.record_button.config(text="Start")
        self.status_label.config(text=f"Saved to {result.csv_path}", fg="#006400")

    def _write_raw_exg(self, exg, sample_ids):
        try:
            self.recorder.write_exg_packet(exg, sample_ids)
        except (OSError, ValueError) as exc:
            self.capture_active = False
            self.recorder.abort()
            self.record_button.config(text="Start")
            self.status_label.config(
                text=(
                    f"Recording stopped; incomplete CSV at "
                    f"{self.recorder.csv_path}: {exc}"
                ),
                fg="#B00020",
            )
            return False
        return True

    # =================================================
    def update_plot(self):
        try:
            if self.ble_connected and not self.window_visible:
                self.root.deiconify()
                self.root.lift()
                self.window_visible = True

            while True:
                try:
                    status_text, status_color = self.status_queue.get_nowait()
                except queue.Empty:
                    break
                self.status_label.config(text=status_text, fg=status_color)

            while True:
                try:
                    acc_x, acc_y, acc_z, exg, sample_ids = self.data_queue.get_nowait()
                except queue.Empty:
                    break

                if not self.capture_active or not self.recorder.is_active:
                    continue

                # Record the decoded EXG values before display filtering.
                if not self._write_raw_exg(exg, sample_ids):
                    continue

                # ---- EXG: each packet adds 13 samples ----
                for i in range(4):
                    self.exg_buf[i] = np.roll(self.exg_buf[i], -13)
                    self.exg_buf[i][-13:] = exg[i]
                self.exg_samples_received = min(
                    WIN_EXG,
                    self.exg_samples_received + len(exg[0]),
                )

                # ---- ACC ----
                for i, acc in enumerate([acc_x, acc_y, acc_z]):
                    n = len(acc)
                    self.acc_buf[i] = np.roll(self.acc_buf[i], -n)
                    self.acc_buf[i][-n:] = acc

            if not self.capture_active or not self.recorder.is_active:
                return

            t_exg = np.linspace(-WIN_SEC // 2, 0, WIN_EXG // 2)
            # Show the newest half of the 10-second buffer (the latest 5
            # seconds) instead of the middle half, which was 2.5 seconds old
            # by the time it reached the right edge of the plot.
            exg_start = WIN_EXG // 2
            exg_end = WIN_EXG

            # ---- FILTER + DISPLAY (only when 2500 samples ready) ----
            for channel_index, line in self.exg_lines.items():
                y = self.exg_buf[channel_index]

                if self.exg_samples_received >= WIN_EXG:
                    yf = ecg_bandpass(y.astype(np.float64), FS_EXG)
                    yf -= np.mean(yf)
                    line.set_data(t_exg, yf[exg_start:exg_end])
                else:
                    line.set_data(t_exg, y[exg_start:exg_end])

            if self.acc_lines:
                acc_start = WIN_ACC // 2
                acc_end = WIN_ACC
                t_acc = np.linspace(-WIN_SEC // 2, 0, WIN_ACC // 2)
                for acc_index, line in enumerate(self.acc_lines):
                    line.set_data(t_acc, self.acc_buf[acc_index, acc_start:acc_end])

            self.canvas.draw_idle()

        finally:
            if not self.exit_flag:
                self.after_id = self.root.after(40, self.update_plot)

    # =================================================
    def on_close(self):
        if self.exit_flag:
            return

        self.exit_flag = True
        if self.recorder.is_active:
            self.stop_recording()

        if (
            self.ble_loop is not None
            and self.ble_main_task is not None
            and not self.ble_main_task.done()
        ):
            self.ble_loop.call_soon_threadsafe(self.ble_main_task.cancel)

        try:
            self.root.after_cancel(self.after_id)
        except Exception:
            pass
        self.root.quit()
        self.root.destroy()

        if (
            self.ble_thread is not None
            and self.ble_thread.is_alive()
            and threading.current_thread() is not self.ble_thread
        ):
            self.ble_thread.join(timeout=3)

    def _handle_sigint(self, signum, frame):
        """Make Ctrl+C close Tk cleanly instead of leaving its main loop alive."""
        self.on_close()

    def report_ble_status(self, message, *, error=False):
        """Send BLE-thread status updates to Tk's main thread and the terminal."""
        prefix = "BLE error" if error else "BLE"
        print(f"[{prefix}] {message}", file=sys.stderr if error else sys.stdout)
        self.status_queue.put((
            f"{prefix}: {message}",
            "#B00020" if error else "#006400",
        ))

    def _run_ble(self):
        try:
            asyncio.run(self.async_main())
        except asyncio.CancelledError:
            pass

    def start(self):
        self.ble_thread = threading.Thread(
            target=self._run_ble,
            daemon=True,
        )
        self.ble_thread.start()

        previous_sigint_handler = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, self._handle_sigint)
        try:
            self.root.mainloop()
        finally:
            signal.signal(signal.SIGINT, previous_sigint_handler)

    async def async_main(self):
        self.ble_loop = asyncio.get_running_loop()
        self.ble_main_task = asyncio.current_task()
        try:
            await self.scan_and_select_device()
            if not self.exit_flag:
                await self.ble_task()
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            message = str(exc)
            if "org.bluez" in message:
                message = (
                    "BlueZ service is unavailable. This Linux/WSL environment "
                    "cannot access a Bluetooth adapter."
                )
            self.report_ble_status(message, error=True)
        finally:
            self.ble_main_task = None
            self.ble_loop = None

    async def scan_and_select_device(self):
        while not self.exit_flag:
            self.report_ble_status(f"Scanning for {BLE_DEVICE_NAME}...")
            devices = await BleakScanner.discover(timeout=BLE_SCAN_TIMEOUT)
            device = next((d for d in devices if d.name == BLE_DEVICE_NAME), None)

            if device is None:
                self.report_ble_status(
                    f"{BLE_DEVICE_NAME} not found; retrying in "
                    f"{BLE_RETRY_DELAY} seconds...",
                    error=True,
                )
                await asyncio.sleep(BLE_RETRY_DELAY)
                continue

            self.device_address = device.address
            self.device_name = device.name
            self.report_ble_status(
                f"Selected {self.device_name} ({self.device_address})"
            )
            return
    # =========================
    # BLE time transfer
    # =========================
    def build_datetime_cmd(self) -> bytes:
        """
        55 03 06 YY MM DD HH mm SS AA
        """
        now = datetime.now()
        return bytes([
            0x55, 0x03, 0x06,
            (now.year - 2000) & 0xFF,
            now.month & 0xFF,
            now.day & 0xFF,
            now.hour & 0xFF,
            now.minute & 0xFF,
            now.second & 0xFF,
            0xAA
        ])

    async def _write_cmd_safe(self, client: BleakClient, data: bytes, *, prefer_response: bool = True):
        """
        Try preferred write mode, fallback automatically.
        """
        if prefer_response:
            try:
                await client.write_gatt_char(self.RX_UUID, data, response=True)
                return
            except Exception:
                await client.write_gatt_char(self.RX_UUID, data, response=False)
                return
        else:
            try:
                await client.write_gatt_char(self.RX_UUID, data, response=False)
                return
            except Exception:
                await client.write_gatt_char(self.RX_UUID, data, response=True)
                return
            
    async def ble_task(self):
        while not self.exit_flag:
            try:
                self.report_ble_status(
                    f"Connecting to {self.device_name} ({self.device_address})..."
                )
                async with BleakClient(self.device_address) as client:
                    await client.start_notify(self.TX_UUID, self.notify_handler)
                    await asyncio.sleep(0.2)
                    await self._write_cmd_safe(client, self.build_datetime_cmd(), prefer_response=True)
                    self.ble_connected = True
                    self.report_ble_status(f"Connected to {self.device_name}")

                    while not self.exit_flag:
                        await asyncio.sleep(1)
            except (AssertionError, BleakError, OSError) as exc:
                self.ble_connected = False
                if self.exit_flag:
                    break
                self.report_ble_status(
                    f"Connection lost ({exc}); retrying in 2 seconds...",
                    error=True,
                )
                await asyncio.sleep(2)

    def notify_handler(self, sender, data: bytearray):
        with self.capture_lock:
            self.raw_buffer.extend(data)
            while len(self.raw_buffer) >= PACKET_LEN:
                pkt = np.frombuffer(self.raw_buffer[:PACKET_LEN], dtype=np.uint8)
                del self.raw_buffer[:PACKET_LEN]
                out = decode_232_packet(pkt)
                if out and self.capture_active:
                    self.data_queue.put(out)

# =====================================================
if __name__ == "__main__":
    BLESensor().start()
