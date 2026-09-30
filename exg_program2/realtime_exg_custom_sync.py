import sys
sys.coinit_flags = 0

try:
    from bleak.backends.winrt.util import allow_sta
    allow_sta()
except ImportError:
    pass

import asyncio
import csv
import os
import struct
import tempfile
import time
from array import array
from typing import NamedTuple
from bleak import BleakClient, BleakScanner
import numpy as np
import queue
import threading
import tkinter as tk
import matplotlib.pyplot as plt
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from datetime import datetime
from pathlib import Path
from scipy.signal import butter, filtfilt
from time_sync import (TickUnwrapper, SyncObservation, fit_clock,
                       anchor_epoch_ns, expand_packet_ticks, load_sync_config,
                       AmbiguousTickGap, NoSyncObservations)

# =====================================================
# Constants
# =====================================================
PACKET_LEN = 232

FS_EXG = 250
WIN_SEC = 10
WIN_EXG = FS_EXG * WIN_SEC      # 2500

EXG_YLIM = (-4.5e-4, 4.5e-4)

BAT = False

# =====================================================
# Developer plot settings
# =====================================================
# EXG channel indices are zero-based (0-3). The label is shown on the Y axis.
available_ch_list = [(0, "CH1"), (1, "CH2"),(2, "CH3"), (3, "CH4")]

def build_plot_specs(available_channels):
    """Validate the developer settings and describe the requested plots."""
    if not isinstance(available_channels, (list, tuple)):
        raise ValueError("available_ch_list must be a list of (channel_index, label) pairs")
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

    if not specs:
        raise ValueError("Configure at least one EXG channel")

    return specs


class RecordingResult:
    def __init__(self, csv_path, timing_path, sample_count):
        self.csv_path = csv_path
        self.timing_path = timing_path
        self.sample_count = sample_count


class RecordingSession:
    """Write decoded, unfiltered EXG samples for the selected channels."""

    def __init__(self, available_channels):
        specs = build_plot_specs(available_channels)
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
        self._file = None
        self._writer = None
        self._ticks = array("Q")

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
            self._writer.writerow([label for _, label in self.channels])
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
        self._ticks = array("Q")
        self.csv_finalized = False
        self.is_active = True
        return self.csv_path

    def write_exg_packet(self, exg, sample_ticks):
        if not self.is_active:
            raise RuntimeError("Cannot write samples without an active recording")

        selected = [exg[channel_index] for channel_index, _ in self.channels]
        packet_length = len(selected[0])
        if any(len(channel_samples) != packet_length for channel_samples in selected):
            raise ValueError("All EXG channels in a packet must have the same sample count")
        if len(sample_ticks) != packet_length:
            raise ValueError("EXG rows and sample ticks differ")

        for sample_index in range(packet_length):
            self._writer.writerow(
                [channel_samples[sample_index] for channel_samples in selected]
            )

        self._file.flush()
        self._ticks.extend(sample_ticks)
        self.sample_count += packet_length

    def stop(self, stop_time=None, *, fit, epoch_anchor):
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
        temp_path = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", newline="", encoding="utf-8",
                                             dir=self.csv_path.parent, suffix=".tmp",
                                             delete=False) as output:
                temp_path = Path(output.name)
                writer = csv.writer(output)
                with self.csv_path.open(newline="", encoding="utf-8") as source:
                    reader = csv.reader(source)
                    writer.writerow(["sample_timestamp_ns", *next(reader)])
                    count = 0
                    for row, tick in zip(reader, self._ticks):
                        writer.writerow([anchor_epoch_ns(epoch_anchor[0], epoch_anchor[1],
                                                          fit.pc_ns(tick)), *row])
                        count += 1
                    if count != self.sample_count or next(reader, None) is not None:
                        raise ValueError("EXG row and tick counts differ")
            os.replace(temp_path, self.csv_path)
            self.csv_finalized = True
            self._ticks = array("Q")
        finally:
            if temp_path is not None:
                temp_path.unlink(missing_ok=True)

        timing_text = "\n".join([
            f"Sample length: {self.sample_count}",
            f"Start time: {self.start_time:%Y/%m/%d %H:%M:%S}",
            f"Stop time: {stop_time:%Y/%m/%d %H:%M:%S}",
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

    if bytes(packet[2:6]) != b"TS01":
        return None
    first_tick, last_tick = struct.unpack_from("<II", packet, 6)
    if first_tick >= 1 << 24 or last_tick >= 1 << 24:
        return None
    offset = 20

    exg = []
    counters = None
    for _ in range(4):
        ch_bytes = packet[offset:offset + 13 * 4]
        offset += 13 * 4
        ch_bytes = np.reshape(ch_bytes, (13, 4)).astype(np.int32)
        channel_counters = tuple(int(n) for n in ch_bytes[:, 3])
        if counters is None:
            counters = channel_counters
        elif channel_counters != counters:
            return None

        v = (
            ch_bytes[:, 2] * (16 ** 4)
            + ch_bytes[:, 1] * (16 ** 2)
            + ch_bytes[:, 0]
        )
        # ch_bytes[:3] is number 0~250 as counter, can serve as interpolation method if ble packet loss
        v = v.astype(np.int64)
        v[v >= (16 ** 6) // 2] -= (16 ** 6)

        exg.append(v * 4.5 / gain / (2 ** 23))

    if any(counters[i] != counters[i - 1] % 250 + 1 for i in range(1, 13)):
        return None
    if any(not 1 <= n <= 250 for n in counters):
        return None
    return TimedPacket(first_tick, last_tick, counters, exg)


class TimedPacket(NamedTuple):
    first_tick: int
    last_tick: int
    counters: tuple[int, ...]
    exg: list

# =====================================================
# BLE + GUI
# =====================================================
class BLESensor:
    RX_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
    TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

    def __init__(self):
        self.sync_config = load_sync_config(Path(__file__).with_name("sync_config.yaml"))
        self.plot_specs = build_plot_specs(available_ch_list)
        self.recorder = RecordingSession(available_ch_list)
        self.capture_lock = threading.Lock()
        self.capture_active = False
        self.exit_flag = False
        self.raw_buffer = bytearray()
        self.data_queue = queue.Queue()
        self.tick_unwrapper = TickUnwrapper()
        self.last_sensor_tick = None
        self.last_counter = None
        self.protocol_ready = False
        self.ble_loop = None
        self.client = None
        self.pending_sync = {}
        self.next_sync_id = 0
        self.next_burst_id = 0
        self.observations = []
        self.epoch_anchor = None
        self.clock_epoch_invalid = False
        self.sync_future = None
        self.background_future = None
        self.close_after_stop = False
        self.recording_state = "ready"

        self.exg_buf = [np.zeros(WIN_EXG) for _ in range(4)]
        self.exg_samples_received = 0

        self.root = tk.Tk()
        self.root.title("BLE EXG Monitor (10s window)")
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        controls = tk.Frame(self.root, padx=8, pady=6)
        controls.pack(side=tk.TOP, fill=tk.X)

        tk.Label(controls, text="Save folder:").grid(row=0, column=0, sticky="w")
        self.save_path_var = tk.StringVar(value=str(Path.cwd()))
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

        for ax, (plot_type, channel_index, label) in zip(self.axes, self.plot_specs):
            ax.set_ylabel(label)
            ax.set_ylim(EXG_YLIM)
            line, = ax.plot([], [], lw=1.2, color="#00FFAA")
            self.exg_lines[channel_index] = line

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
        self.record_button.config(state=tk.DISABLED)

        self.canvas = FigureCanvasTkAgg(self.fig, master=self.root)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)

        self.after_id = self.root.after(40, self.update_plot)

    # =================================================
    def toggle_recording(self):
        if self.recording_state == "recording":
            self.stop_recording()
        elif self.recording_state == "ready":
            self.start_recording()

    def start_recording(self, start_time=None):
        if not (self.protocol_ready and self.client is not None and self.ble_loop is not None):
            self.status_label.config(text="Waiting for compatible TS01 stream", fg="#B00020")
            return
        if self.recording_state != "ready":
            return
        self.recording_state = "syncing"
        self.record_button.config(state=tk.DISABLED)
        self.status_label.config(text=f"同步中 (0/{self.sync_config.initial_exchanges})", fg="#8B6508")
        save_directory = self.save_path_var.get()
        filename = self.filename_var.get()
        self.sync_future = asyncio.run_coroutine_threadsafe(
            self._initial_sync(save_directory, filename, start_time), self.ble_loop)

    def _activate_recording(self, save_directory, filename, start_time, anchor):
        try:
            csv_path = self.recorder.start(
                save_directory,
                filename,
                start_time,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            self.recording_state = "ready"
            self.record_button.config(state=tk.NORMAL if self.protocol_ready else tk.DISABLED)
            self.status_label.config(text=f"Cannot start: {exc}", fg="#B00020")
            return

        self.epoch_anchor = anchor
        self.clock_epoch_invalid = False
        self.exg_buf = [np.zeros(WIN_EXG) for _ in range(4)]
        self.exg_samples_received = 0
        for line in self.exg_lines.values():
            line.set_data([], [])
        self.canvas.draw_idle()

        with self.capture_lock:
            while True:
                try:
                    self.data_queue.get_nowait()
                except queue.Empty:
                    break
            self.capture_active = True
        self.recording_state = "recording"
        self.record_button.config(text="Stop", state=tk.NORMAL)
        self.status_label.config(text=f"Recording to {csv_path}", fg="#006400")
        self.background_future = asyncio.run_coroutine_threadsafe(
            self._background_sync_loop(), self.ble_loop)

    def stop_recording(self, stop_time=None):
        if self.recording_state != "recording":
            return
        stop_time = stop_time or datetime.now()
        self.recording_state = "stopping"
        self.record_button.config(state=tk.DISABLED)
        with self.capture_lock:
            self.capture_active = False

        while True:
            try:
                exg, sample_ticks = self.data_queue.get_nowait()
            except queue.Empty:
                break
            if not self._write_raw_exg(exg, sample_ticks):
                return

        self.status_label.config(text="Final synchronization...", fg="#8B6508")
        self.sync_future = asyncio.run_coroutine_threadsafe(
            self._final_sync(stop_time), self.ble_loop)

    def _finish_stop(self, stop_time):
        try:
            fit = fit_clock(self.observations, self.sync_config.lowest_rtt_fraction)
        except NoSyncObservations as exc:
            self.recording_state = "ready"
            self.record_button.config(text="Start", state=tk.NORMAL if self.protocol_ready else tk.DISABLED)
            self.status_label.config(text=f"Cannot finalize timestamps: {exc}", fg="#B00020")
            if self.close_after_stop:
                self._destroy_window()
            return

        try:
            result = self.recorder.stop(stop_time, fit=fit, epoch_anchor=self.epoch_anchor)
        except (OSError, ValueError) as exc:
            if not self.recorder.is_active:
                self.recording_state = "ready"
                self.record_button.config(text="Start", state=tk.NORMAL if self.protocol_ready else tk.DISABLED)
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
            if self.close_after_stop:
                self._destroy_window()
            return
        except RuntimeError as exc:
            self.status_label.config(text=f"Cannot stop cleanly: {exc}", fg="#B00020")
            if self.close_after_stop:
                self._destroy_window()
            return

        self.recording_state = "ready"
        self.record_button.config(text="Start", state=tk.NORMAL if self.protocol_ready else tk.DISABLED)
        self.status_label.config(
            text=f"Saved to {result.csv_path}; accepted {fit.accepted_count}, skew {fit.skew_ppm:.1f} ppm",
            fg="#006400")
        if self.close_after_stop:
            self._destroy_window()

    def _write_raw_exg(self, exg, sample_ticks):
        try:
            self.recorder.write_exg_packet(exg, sample_ticks)
        except (OSError, ValueError) as exc:
            self.capture_active = False
            self.recorder.abort()
            self.recording_state = "ready"
            self.record_button.config(text="Start", state=tk.NORMAL if self.protocol_ready else tk.DISABLED)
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
            while True:
                try:
                    exg, sample_ticks = self.data_queue.get_nowait()
                except queue.Empty:
                    break

                if not self.capture_active or not self.recorder.is_active:
                    continue

                # Record the decoded EXG values before display filtering.
                if not self._write_raw_exg(exg, sample_ticks):
                    continue

                # ---- EXG: each packet adds 13 samples ----
                for i in range(4):
                    self.exg_buf[i] = np.roll(self.exg_buf[i], -13)
                    self.exg_buf[i][-13:] = exg[i]
                self.exg_samples_received = min(
                    WIN_EXG,
                    self.exg_samples_received + len(exg[0]),
                )

            if not self.capture_active or not self.recorder.is_active:
                return

            t_exg = np.linspace(-WIN_SEC // 2, 0, WIN_EXG // 2)
            exg_start = WIN_EXG // 4
            exg_end = 3 * WIN_EXG // 4

            # ---- FILTER + DISPLAY (only when 2500 samples ready) ----
            for channel_index, line in self.exg_lines.items():
                y = self.exg_buf[channel_index]

                if self.exg_samples_received >= WIN_EXG:
                    yf = ecg_bandpass(y.astype(np.float64), FS_EXG)
                    yf -= np.mean(yf)
                    line.set_data(t_exg, yf[exg_start:exg_end])
                else:
                    line.set_data(t_exg, y[exg_start:exg_end])

            self.canvas.draw_idle()

        finally:
            if not self.exit_flag:
                self.after_id = self.root.after(40, self.update_plot)

    # =================================================
    def on_close(self):
        if self.recording_state == "recording":
            self.close_after_stop = True
            self.stop_recording()
            return
        if self.recording_state == "stopping":
            self.close_after_stop = True
            return
        if self.recording_state == "syncing" and self.sync_future:
            self.sync_future.cancel()
        self._destroy_window()

    def _destroy_window(self):
        self.exit_flag = True
        if self.background_future:
            self.background_future.cancel()
        try:
            self.root.after_cancel(self.after_id)
        except Exception:
            pass
        self.root.destroy()

    def start(self):
        threading.Thread(
            target=lambda: asyncio.run(self.async_main()),
            daemon=True
        ).start()
        self.root.mainloop()

    async def async_main(self):
        self.ble_loop = asyncio.get_running_loop()
        await self.scan_and_select_device()
        await self.ble_task()

    async def scan_and_select_device(self):
        while True:
            devices = await BleakScanner.discover(timeout=8)
            devices = [d for d in devices if d.name]

            if not devices:
                print("No BLE devices found. Press r to rescan.")
            else:
                for i, d in enumerate(devices):
                    print(f"[{i}] {d.name} {d.address}")

            sel = input("Select index (or r to rescan): ").strip().lower()

            if sel == "r":
                continue
            if not sel.isdigit():
                print("Invalid input.")
                continue

            idx = int(sel)
            if idx < 0 or idx >= len(devices):
                print("Index out of range.")
                continue

            self.device_address = devices[idx].address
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

    def _ui(self, callback, *args):
        if not self.exit_flag:
            self.root.after(0, lambda: callback(*args))

    def _sync_failed(self, message):
        if self.recording_state == "syncing":
            self.recording_state = "ready"
            self.record_button.config(state=tk.NORMAL if self.protocol_ready else tk.DISABLED)
            self.status_label.config(text=f"Initial sync failed: {message}", fg="#B00020")
        if self.close_after_stop:
            self._destroy_window()

    async def _one_exchange(self, burst_id):
        sync_id = self.next_sync_id & 0xFFFF
        self.next_sync_id += 1
        future = self.ble_loop.create_future()
        self.pending_sync[sync_id] = future
        p1 = time.perf_counter_ns()
        try:
            await self.client.write_gatt_char(
                self.RX_UUID, b"SY01" + sync_id.to_bytes(2, "little"), response=False)
            m2_raw, m3_raw, p4 = await asyncio.wait_for(
                future, self.sync_config.response_timeout_ms / 1000)
            m2 = self.tick_unwrapper.project(m2_raw, p4)
            service_ticks = (m3_raw - m2_raw) & ((1 << 24) - 1)
            if service_ticks >= 1 << 23:
                raise AmbiguousTickGap("Sync response tick interval is ambiguous")
            m3 = m2 + service_ticks
            self.tick_unwrapper.latest = max(self.tick_unwrapper.latest, m3)
            return SyncObservation(sync_id, p1, m2, m3, p4, burst_id)
        finally:
            self.pending_sync.pop(sync_id, None)

    async def run_sync_burst(self, client, count, burst_id, progress=None):
        if self.client is not client:
            raise ConnectionError("BLE connection changed")
        if not hasattr(self, "sync_lock"):
            self.sync_lock = asyncio.Lock()
        completed = []
        async with self.sync_lock:
            for index in range(count):
                if self.client is not client:
                    raise ConnectionError("BLE disconnected")
                try:
                    completed.append(await self._one_exchange(burst_id))
                except (asyncio.TimeoutError, AmbiguousTickGap, OSError) as exc:
                    print(f"Sync exchange {index + 1}/{count}: {exc}")
                if progress:
                    self._ui(progress, index + 1, count)
                if index + 1 < count:
                    await asyncio.sleep(self.sync_config.exchange_interval_ms / 1000)
        return completed

    def _show_sync_progress(self, done, total):
        if self.recording_state == "syncing":
            self.status_label.config(text=f"同步中 ({done}/{total})", fg="#8B6508")

    async def _initial_sync(self, save_directory, filename, start_time):
        try:
            self.observations = []
            burst_id = self.next_burst_id
            self.next_burst_id += 1
            observed = await self.run_sync_burst(
                self.client, self.sync_config.initial_exchanges, burst_id,
                self._show_sync_progress)
            fit = fit_clock(observed, self.sync_config.lowest_rtt_fraction)
            if fit.accepted_count < self.sync_config.minimum_initial_accepted:
                raise ValueError(f"Only {fit.accepted_count} accepted exchanges")
            self.observations.extend(observed)
            before = time.perf_counter_ns()
            epoch = time.time_ns()
            after = time.perf_counter_ns()
            self._ui(self._activate_recording, save_directory, filename, start_time,
                     (epoch, (before + after) // 2))
        except asyncio.CancelledError:
            self._ui(self._sync_failed, "cancelled")
            raise
        except Exception as exc:
            self._ui(self._sync_failed, str(exc))

    async def _background_sync_loop(self):
        while self.recording_state == "recording" and self.client is not None:
            await asyncio.sleep(self.sync_config.background_interval_s)
            if self.recording_state != "recording" or self.client is None:
                break
            try:
                burst_id = self.next_burst_id
                self.next_burst_id += 1
                self.observations.extend(await self.run_sync_burst(
                    self.client, self.sync_config.background_exchanges, burst_id))
            except (ConnectionError, OSError) as exc:
                print(f"Background sync: {exc}")

    async def _final_sync(self, stop_time):
        if self.background_future:
            self.background_future.cancel()
        if self.client is not None and not self.clock_epoch_invalid:
            try:
                burst_id = self.next_burst_id
                self.next_burst_id += 1
                self.observations.extend(await self.run_sync_burst(
                    self.client, self.sync_config.final_exchanges, burst_id))
            except (ConnectionError, OSError) as exc:
                print(f"Final sync fallback: {exc}")
        self._ui(self._finish_stop, stop_time)

    async def ble_task(self):
        while not self.exit_flag:
            try:
                async with BleakClient(self.device_address) as client:
                    self.client = client
                    self.tick_unwrapper = TickUnwrapper()
                    self.last_sensor_tick = None
                    self.last_counter = None
                    self.raw_buffer.clear()
                    self.protocol_ready = False
                    self.clock_epoch_invalid = False
                    await client.start_notify(self.TX_UUID, self.notify_handler)
                    await asyncio.sleep(0.2)
                    await self._write_cmd_safe(client, self.build_datetime_cmd(), prefer_response=True)

                    while not self.exit_flag:
                        await asyncio.sleep(1)
            except Exception as exc:
                print(f"BLE connection: {exc}")
            finally:
                self.client = None
                for future in self.pending_sync.values():
                    if not future.done():
                        future.set_exception(ConnectionError("BLE disconnected"))
                self.pending_sync.clear()
                self._ui(self._connection_lost)
            if not self.exit_flag:
                await asyncio.sleep(1)

    def _connection_lost(self):
        self.protocol_ready = False
        self.record_button.config(state=tk.DISABLED)
        if self.recording_state == "recording":
            self.stop_recording()
        elif self.recording_state == "syncing":
            self._sync_failed("BLE disconnected")
        elif self.recording_state == "ready":
            self.status_label.config(text="BLE disconnected", fg="#B00020")

    def _clock_lost(self):
        if self.recording_state == "recording":
            self.stop_recording()
        elif self.recording_state == "syncing":
            if self.sync_future:
                self.sync_future.cancel()
            self._sync_failed("RTC epoch ambiguous")
        else:
            self.status_label.config(text="RTC epoch ambiguous; waiting for a new stream",
                                     fg="#B00020")

    def notify_handler(self, sender, data: bytearray):
        p4 = time.perf_counter_ns()
        if len(data) == 14 and data[:4] == b"SR01":
            sync_id, m2, m3 = struct.unpack_from("<HII", data, 4)
            future = self.pending_sync.get(sync_id)
            if future is not None and not future.done():
                def complete_response():
                    if not future.done():
                        future.set_result((m2, m3, p4))
                self.ble_loop.call_soon_threadsafe(complete_response)
            return
        with self.capture_lock:
            self.raw_buffer.extend(data)
            while len(self.raw_buffer) >= PACKET_LEN:
                pkt = np.frombuffer(self.raw_buffer[:PACKET_LEN], dtype=np.uint8)
                del self.raw_buffer[:PACKET_LEN]
                out = decode_232_packet(pkt)
                if out is None:
                    continue
                try:
                    sample_ticks = expand_packet_ticks(out.first_tick, out.last_tick,
                                                       out.counters, self.tick_unwrapper,
                                                       p4)
                except AmbiguousTickGap as exc:
                    print(f"Invalid packet time: {exc}")
                    self.capture_active = False
                    self.clock_epoch_invalid = True
                    self.protocol_ready = False
                    self.tick_unwrapper = TickUnwrapper()
                    self.last_sensor_tick = None
                    self.last_counter = None
                    self._ui(self._clock_lost)
                    continue
                except ValueError as exc:
                    print(f"Invalid packet time: {exc}")
                    continue
                if self.last_sensor_tick is not None and sample_ticks[0] <= self.last_sensor_tick:
                    print("Out-of-order sensor tick; dropping packet")
                    continue
                if self.last_counter is not None and out.counters[0] != self.last_counter % 250 + 1:
                    print("EXG packet loss or counter gap")
                self.last_sensor_tick = sample_ticks[-1]
                self.last_counter = out.counters[-1]
                if not self.protocol_ready:
                    self.protocol_ready = True
                    self._ui(self._stream_ready)
                if self.capture_active:
                    self.data_queue.put((out.exg, sample_ticks))

    def _stream_ready(self):
        if self.recording_state == "ready" and self.client is not None:
            self.record_button.config(state=tk.NORMAL)
            self.status_label.config(text="Ready", fg="#006400")

# =====================================================
if __name__ == "__main__":
    BLESensor().start()
