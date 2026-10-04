import sys
if sys.platform == "win32":
    sys.coinit_flags = 0
    try:
        from bleak.backends.winrt.util import allow_sta
        allow_sta()
    except ImportError:
        pass

import asyncio
import csv
import json
import os
import re
import signal
import struct
import tempfile
import time
from array import array
from concurrent.futures import TimeoutError as FutureTimeoutError
from typing import NamedTuple
from bleak import BleakClient, BleakScanner
from bleak.exc import BleakError
import numpy as np
import queue
import threading
import tkinter as tk
import matplotlib.pyplot as plt
import matplotlib.patheffects as path_effects
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from datetime import datetime
from pathlib import Path
from scipy.signal import butter, filtfilt
from time_sync import (TickUnwrapper, SyncObservation, expand_packet_ticks,
                       fit_clock, load_sync_config, anchor_epoch_ns,
                       AmbiguousTickGap, NoSyncObservations)
from protocol import (DataFrame, SyncResponse, NUSStreamParser,
                      build_datetime_command, build_sync_request)

# =====================================================
# Constants
# =====================================================
FS_EXG = 250  # Nominal rate for plot/filter settings; CSV timing uses sensor ticks.
WIN_SEC = 10
WIN_EXG = FS_EXG * WIN_SEC      # 2500

EXG_YLIM = (-4.5e-4, 4.5e-4)

BAT = False

# Match the same advertised device selected by exg_program automatically.
BLE_DEVICE_NAME = "EXG_34DA4082"
BLE_SCAN_TIMEOUT = 8
BLE_RETRY_DELAY = 2
POST_DATETIME_SETTLE_SECONDS = 1
DEFAULT_SESSIONS_DIRECTORY = Path(__file__).resolve().parent.parent / "sessions"

# Receiver-side channel switches. Disabled channels are still present in the
# BLE packet, but are not plotted, filtered, buffered, or written to CSV.
CH1_ENABLED = True
CH2_ENABLED = False
CH3_ENABLED = False
CH4_ENABLED = False

# =====================================================
# Developer plot settings
# =====================================================
available_ch_list = [
    (channel_index, label)
    for channel_index, label, enabled in (
        (0, "CH1", CH1_ENABLED),
        (1, "CH2", CH2_ENABLED),
        (2, "CH3", CH3_ENABLED),
        (3, "CH4", CH4_ENABLED),
    )
    if enabled
]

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


def next_session_filename(save_directory):
    """Return the next unused sessionNN filename in the save directory."""
    directory = Path(str(save_directory).strip()).expanduser()
    used_ids = []
    if directory.is_dir():
        pattern = re.compile(
            r"^session(\d+)(?:\.csv|_recordingTime\.txt)$",
            re.IGNORECASE,
        )
        for path in directory.iterdir():
            match = pattern.match(path.name)
            if match:
                used_ids.append(int(match.group(1)))

    session_id = max(used_ids, default=0) + 1
    return f"session{session_id:02d}"


def recording_output_exists(save_directory, filename):
    """Return whether the requested CSV or its timing sidecar already exists."""
    directory = Path(str(save_directory).strip()).expanduser()
    normalized = str(filename).strip()
    if not normalized:
        return False
    if normalized.lower().endswith(".csv"):
        normalized = normalized[:-4]
    return any(
        (directory / candidate).exists()
        for candidate in (f"{normalized}.csv", f"{normalized}_recordingTime.txt")
    )


def create_session_directory(sessions_root, now=None):
    """Atomically create the next YYMMDD_N recording directory."""
    now = now or datetime.now()
    root = Path(str(sessions_root).strip()).expanduser()
    if not str(sessions_root).strip():
        raise ValueError("Sessions folder is required")
    root.mkdir(parents=True, exist_ok=True)
    prefix = now.strftime("%y%m%d")
    session_number = 1
    while True:
        session_directory = root / f"{prefix}_{session_number}"
        try:
            session_directory.mkdir()
            return session_directory
        except FileExistsError:
            session_number += 1


def write_session_state(
    session_directory,
    *,
    state,
    start_epoch_ns,
    stop_epoch_ns=None,
):
    """Publish recording state atomically for the camera process."""
    session_directory = Path(session_directory)
    state_path = session_directory / "session.json"
    payload = {
        "session_id": session_directory.name,
        "state": state,
        "start_epoch_ns": start_epoch_ns,
        "start_time": datetime.fromtimestamp(
            start_epoch_ns / 1_000_000_000
        ).astimezone().isoformat(timespec="milliseconds"),
        "stop_epoch_ns": stop_epoch_ns,
        "stop_time": (
            datetime.fromtimestamp(stop_epoch_ns / 1_000_000_000)
            .astimezone()
            .isoformat(timespec="milliseconds")
            if stop_epoch_ns is not None
            else None
        ),
    }
    temporary_path = state_path.with_suffix(".json.tmp")
    with temporary_path.open("w", encoding="utf-8") as output:
        json.dump(payload, output, ensure_ascii=False, indent=2)
        output.write("\n")
    os.replace(temporary_path, state_path)
    return state_path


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
        self.start_epoch_ns = None
        self.csv_finalized = False
        self._file = None
        self._writer = None
        self._ticks = array("Q")

    def start(
        self,
        save_directory,
        csv_filename,
        start_time=None,
        *,
        start_epoch_ns=None,
    ):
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

        if start_epoch_ns is None:
            start_epoch_ns = time.time_ns()
        self.start_epoch_ns = start_epoch_ns
        if start_time is None:
            self.start_time = datetime.fromtimestamp(
                self.start_epoch_ns / 1_000_000_000
            )
        else:
            self.start_time = start_time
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
                [
                    *[
                        channel_samples[sample_index]
                        for channel_samples in selected
                    ],
                ]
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

        temporary_path = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                newline="",
                encoding="utf-8",
                dir=self.csv_path.parent,
                suffix=".tmp",
                delete=False,
            ) as output:
                temporary_path = Path(output.name)
                writer = csv.writer(output)
                with self.csv_path.open(newline="", encoding="utf-8") as source:
                    reader = csv.reader(source)
                    writer.writerow(["sample_timestamp_ns", *next(reader)])
                    written_count = 0
                    for row, tick in zip(reader, self._ticks):
                        timestamp_ns = anchor_epoch_ns(
                            epoch_anchor[0],
                            epoch_anchor[1],
                            fit.pc_ns(tick),
                        )
                        writer.writerow([timestamp_ns, *row])
                        written_count += 1
                    if (
                        written_count != self.sample_count
                        or next(reader, None) is not None
                    ):
                        raise ValueError("EXG row and tick counts differ")
            os.replace(temporary_path, self.csv_path)
            self.csv_finalized = True
            self._ticks = array("Q")
        finally:
            if temporary_path is not None:
                temporary_path.unlink(missing_ok=True)

        timing_text = "\n".join([
            f"Sample length: {self.sample_count}",
            f"Start time: {self.start_time:%Y/%m/%d %H:%M:%S}",
            f"Stop time: {stop_time:%Y/%m/%d %H:%M:%S}",
            "Clock sync: SY01/SR01",
            f"Accepted exchanges: {fit.accepted_count}",
            f"Clock skew: {fit.skew_ppm:.3f} ppm",
            f"Fitted sensor tick rate: {1_000_000_000 / fit.ns_per_tick:.6f} Hz",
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
        if not (packet[0] == 173 and packet[1] == 222
                and packet[-2] == 239 and packet[-1] == 190):
            print('[ERROR] wrong packet in BAT mode!')
            return None
    else:
        if not (packet[0] == 173 and packet[1] == 222
                and packet[-4] == 239 and packet[-3] == 190):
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
        self.enabled_exg_channels = [
            channel_index
            for plot_type, channel_index, _label in self.plot_specs
            if plot_type == "exg"
        ]
        self.recorder = RecordingSession(available_ch_list)
        self.capture_lock = threading.Lock()
        self.capture_active = False
        self.exit_flag = False
        self.shutdown_requested = False
        self.stream_parser = NUSStreamParser()
        self.data_queue = queue.Queue()
        self.tick_unwrapper = TickUnwrapper(self.sync_config.sensor_tick_hz)
        self.last_sensor_tick = None
        self.last_counter = None
        self.protocol_ready = False
        self.clock_sync_ready = False
        self.ble_loop = None
        self.client = None
        self.pending_sync = {}
        self.next_sync_id = 0
        self.next_burst_id = 0
        self.observations = []
        self.epoch_anchor = None
        self.background_future = None
        self.warmup_task = None
        self.sync_future = None
        self.close_after_stop = False
        self.recording_state = "ready"
        self.active_session_directory = None
        self.active_session_start_epoch_ns = None

        self.exg_buf = [np.zeros(WIN_EXG) for _ in range(4)]
        self.exg_samples_received = 0
        self.total_exg_samples_received = 0
        self.recording_marker_indices = {"start": None, "stop": None}
        self.filter_ready_sample_index = None

        self.root = tk.Tk()
        self.root.title("BLE EXG Monitor (10s window)")
        self.window_visible = False
        self.root.withdraw()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

        controls = tk.Frame(self.root, padx=8, pady=6)
        controls.pack(side=tk.TOP, fill=tk.X)

        tk.Label(controls, text="Sessions folder:").grid(row=0, column=0, sticky="w")
        default_save_directory = DEFAULT_SESSIONS_DIRECTORY
        self.save_path_var = tk.StringVar(value=str(default_save_directory))
        tk.Entry(controls, textvariable=self.save_path_var, width=50).grid(
            row=0, column=1, padx=(6, 12), sticky="ew"
        )

        self.record_button = tk.Button(
            controls,
            text="Start",
            width=10,
            command=self.toggle_recording,
        )
        self.record_button.grid(row=0, column=2, padx=(6, 0))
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
        self.recording_marker_lines = {"start": [], "stop": []}
        self.filter_ready_marker_lines = []

        for ax, (plot_type, channel_index, label) in zip(self.axes, self.plot_specs):
            ax.set_ylabel(label)
            ax.set_ylim(EXG_YLIM)
            line, = ax.plot([], [], lw=1.2, color="#00FFAA")
            self.exg_lines[channel_index] = line
            self.recording_marker_lines["start"].append(
                ax.axvline(
                    0,
                    color="#FF3030",
                    linewidth=1.8,
                    visible=False,
                    zorder=5,
                )
            )
            self.recording_marker_lines["stop"].append(
                ax.axvline(
                    0,
                    color="#FF3030",
                    linewidth=1.8,
                    linestyle="--",
                    visible=False,
                    zorder=5,
                )
            )
            filter_ready_line = ax.axvline(
                0,
                color="#000000",
                linewidth=2.0,
                visible=False,
                zorder=4,
            )
            filter_ready_line.set_path_effects([
                path_effects.Stroke(linewidth=3.5, foreground="#FFFFFF"),
                path_effects.Normal(),
            ])
            self.filter_ready_marker_lines.append(filter_ready_line)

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
        if not (self.protocol_ready and self.client is not None):
            self.status_label.config(text="Waiting for compatible TS01 stream", fg="#B00020")
            return
        if not self.clock_sync_ready:
            self.status_label.config(
                text="Waiting for synchronized device clock",
                fg="#B00020",
            )
            return
        if self.filter_ready_sample_index is None:
            self.status_label.config(
                text="Waiting for 10-second waveform/time calibration",
                fg="#8B6508",
            )
            return
        if self.recording_state != "ready":
            return
        start_epoch_ns = (
            round(start_time.timestamp() * 1_000_000_000)
            if start_time is not None
            else time.time_ns()
        )
        start_time = start_time or datetime.fromtimestamp(
            start_epoch_ns / 1_000_000_000
        ).astimezone()

        try:
            with self.capture_lock:
                if not self._drain_data_queue():
                    return
                session_directory = create_session_directory(
                    self.save_path_var.get(),
                    start_time,
                )
                csv_path = self.recorder.start(
                    session_directory,
                    "exg",
                    start_time,
                    start_epoch_ns=start_epoch_ns,
                )
                write_session_state(
                    session_directory,
                    state="recording",
                    start_epoch_ns=start_epoch_ns,
                )
                self.active_session_directory = session_directory
                self.active_session_start_epoch_ns = start_epoch_ns
                self.recording_marker_indices["start"] = (
                    self.total_exg_samples_received
                )
                self.recording_marker_indices["stop"] = None
                self.capture_active = True
        except (OSError, ValueError, RuntimeError) as exc:
            self.capture_active = False
            if self.recorder.is_active:
                self.recorder.abort()
            self.active_session_directory = None
            self.active_session_start_epoch_ns = None
            self.recording_state = "ready"
            self.record_button.config(
                text="Start",
                state=tk.NORMAL if self.protocol_ready else tk.DISABLED,
            )
            self.status_label.config(text=f"Cannot start: {exc}", fg="#B00020")
            return

        self.recording_state = "recording"
        self.record_button.config(text="Stop", state=tk.NORMAL)
        self.status_label.config(text=f"Recording to {csv_path}", fg="#006400")
        loop = self.ble_loop
        if loop is not None and loop.is_running():
            self.background_future = asyncio.run_coroutine_threadsafe(
                self._background_sync_loop(),
                loop,
            )
        self._update_recording_markers()
        self.canvas.draw_idle()
        print(f"Recording started: {csv_path}", flush=True)

    def stop_recording(self, stop_time=None, *, final_sync=True):
        if self.recording_state != "recording":
            return
        stop_epoch_ns = (
            round(stop_time.timestamp() * 1_000_000_000)
            if stop_time is not None
            else time.time_ns()
        )
        stop_time = stop_time or datetime.fromtimestamp(
            stop_epoch_ns / 1_000_000_000
        ).astimezone()
        self.recording_state = "stopping"
        self.record_button.config(state=tk.DISABLED)
        with self.capture_lock:
            self.capture_active = False
            if not self._drain_data_queue():
                return
            self.recording_marker_indices["stop"] = (
                self.total_exg_samples_received
            )
        self._update_recording_markers()
        self.canvas.draw_idle()

        if self.background_future is not None:
            self.background_future.cancel()
            self.background_future = None

        state_error = None
        if (
            self.active_session_directory is not None
            and self.active_session_start_epoch_ns is not None
        ):
            try:
                write_session_state(
                    self.active_session_directory,
                    state="stopped",
                    start_epoch_ns=self.active_session_start_epoch_ns,
                    stop_epoch_ns=stop_epoch_ns,
                )
            except OSError as exc:
                state_error = exc

        loop = self.ble_loop
        if (
            loop is not None
            and loop.is_running()
            and self.client is not None
            and self.clock_sync_ready
            and final_sync
        ):
            self.status_label.config(text="Final clock synchronization...", fg="#8B6508")
            self.sync_future = asyncio.run_coroutine_threadsafe(
                self._final_sync(stop_time, state_error),
                loop,
            )
            return
        self._finish_stop(stop_time, state_error)

    def _finish_stop(self, stop_time, state_error):
        """Fit all clock observations and finalize the timestamped CSV."""
        try:
            fit = fit_clock(
                list(self.observations),
                self.sync_config.lowest_rtt_fraction,
                self.sync_config.sensor_tick_hz,
            )
            result = self.recorder.stop(
                stop_time,
                fit=fit,
                epoch_anchor=self.epoch_anchor,
            )
        except (OSError, ValueError, NoSyncObservations) as exc:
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
        if state_error is None:
            status = (
                f"Saved to {result.csv_path.parent}; "
                f"accepted {fit.accepted_count}, skew {fit.skew_ppm:.1f} ppm"
            )
            status_color = "#006400"
        else:
            status = f"EXG saved, but camera stop signal failed: {state_error}"
            status_color = "#B00020"
        self.status_label.config(text=status, fg=status_color)
        print(f"Recording saved: {result.csv_path}", flush=True)
        self.sync_future = None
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

    def _consume_packet(self, exg, sample_ticks, should_record):
        """Write a marked packet and always advance the continuous plot."""
        if should_record and self.recorder.is_active:
            if not self._write_raw_exg(exg, sample_ticks):
                return False

        for channel_index in self.enabled_exg_channels:
            self.exg_buf[channel_index] = np.roll(
                self.exg_buf[channel_index],
                -len(exg[channel_index]),
            )
            self.exg_buf[channel_index][-len(exg[channel_index]):] = exg[channel_index]
        sample_count = len(exg[0])
        self.exg_samples_received = min(
            WIN_EXG,
            self.exg_samples_received + sample_count,
        )
        self.total_exg_samples_received += sample_count
        if (
            self.filter_ready_sample_index is None
            and self.exg_samples_received >= WIN_EXG
        ):
            self.filter_ready_sample_index = self.total_exg_samples_received
            self._filter_calibration_ready()
        return True

    def _drain_data_queue(self):
        """Consume all packets currently waiting for the Tk plot thread."""
        while True:
            try:
                packet = self.data_queue.get_nowait()
            except queue.Empty:
                return True
            if not self._consume_packet(*packet):
                return False

    def _update_recording_markers(self):
        """Keep recording and filter-ready markers fixed in the rolling view."""
        visible_seconds = WIN_SEC / 2
        for marker_name, sample_index in self.recording_marker_indices.items():
            marker_x = None
            if sample_index is not None:
                marker_x = -(
                    self.total_exg_samples_received - sample_index
                ) / FS_EXG
            visible = (
                marker_x is not None
                and -visible_seconds <= marker_x <= 0
            )
            for line in self.recording_marker_lines[marker_name]:
                if marker_x is not None:
                    line.set_xdata([marker_x, marker_x])
                line.set_visible(visible)

        filter_ready_x = None
        if self.filter_ready_sample_index is not None:
            filter_ready_x = -(
                self.total_exg_samples_received
                - self.filter_ready_sample_index
            ) / FS_EXG
        filter_ready_visible = (
            filter_ready_x is not None
            and -visible_seconds <= filter_ready_x <= 0
        )
        for line in self.filter_ready_marker_lines:
            if filter_ready_x is not None:
                line.set_xdata([filter_ready_x, filter_ready_x])
            line.set_visible(filter_ready_visible)

    # =================================================
    def update_plot(self):
        try:
            while True:
                try:
                    exg, sample_ticks, should_record = self.data_queue.get_nowait()
                except queue.Empty:
                    break

                if not self._consume_packet(exg, sample_ticks, should_record):
                    continue

            if self.exg_samples_received == 0:
                return

            t_exg = np.linspace(-WIN_SEC // 2, 0, WIN_EXG // 2)
            # Display the newest five seconds.  The previous middle-half slice
            # stopped 2.5 seconds before the newest sample and looked like BLE
            # transport latency even though recording itself was current.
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

            self._update_recording_markers()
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
        self._destroy_window()

    def _destroy_window(self):
        self.exit_flag = True
        if self.warmup_task is not None:
            loop = self.ble_loop
            if loop is not None and loop.is_running():
                loop.call_soon_threadsafe(self.warmup_task.cancel)
            self.warmup_task = None
        if self.sync_future is not None:
            self.sync_future.cancel()
            self.sync_future = None
        if self.background_future is not None:
            self.background_future.cancel()
            self.background_future = None
        self._request_ble_disconnect(wait=True)
        try:
            self.root.after_cancel(self.after_id)
        except Exception:
            pass
        self.root.destroy()

    def start(self):
        if threading.current_thread() is threading.main_thread():
            signal.signal(signal.SIGINT, self._signal_shutdown)
            signal.signal(signal.SIGTERM, self._signal_shutdown)
        threading.Thread(
            target=lambda: asyncio.run(self.async_main()),
            daemon=True
        ).start()
        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            self._signal_shutdown(signal.SIGINT, None)

    def _signal_shutdown(self, signum, _frame):
        """Schedule non-blocking shutdown; a second signal forces an exit."""
        if self.shutdown_requested:
            print("Forcing receiver shutdown.", flush=True)
            os._exit(128 + signum)

        self.shutdown_requested = True
        print(f"Stopping receiver (signal {signum})...", flush=True)
        self.exit_flag = True
        try:
            self.root.after(0, self._finish_signal_shutdown)
        except tk.TclError:
            os._exit(128 + signum)

    def _finish_signal_shutdown(self):
        """Run signal cleanup from Tk's event loop without waiting on BlueZ."""
        if self.recording_state == "recording":
            self.stop_recording(final_sync=False)
        else:
            with self.capture_lock:
                self.capture_active = False
        if self.recorder.is_active:
            self.recorder.abort()
        self._request_ble_disconnect(wait=False)
        try:
            self.root.quit()
            self.root.destroy()
        except tk.TclError:
            pass

    async def _disconnect_active_client(self):
        client = self.client
        if client is not None and client.is_connected:
            try:
                await client.disconnect()
            except Exception as exc:
                print(f"BLE disconnect: {exc}", flush=True)

    def _request_ble_disconnect(self, *, wait):
        loop = self.ble_loop
        if loop is None or not loop.is_running() or self.client is None:
            return
        future = asyncio.run_coroutine_threadsafe(
            self._disconnect_active_client(),
            loop,
        )
        if wait:
            try:
                future.result(timeout=1)
            except FutureTimeoutError:
                # BlueZ normally drops the link before Bleak finishes all of
                # its local teardown.  Do not make Ctrl-C wait for that book-
                # keeping; the scheduled disconnect has already been sent.
                pass
            except Exception as exc:
                print(f"BLE shutdown did not finish cleanly: {exc}", flush=True)

    async def async_main(self):
        self.ble_loop = asyncio.get_running_loop()
        await self.scan_and_select_device()
        await self.ble_task()

    async def scan_and_select_device(self):
        """Continuously find and select the configured EXG device by name."""
        while not self.exit_flag:
            scan_message = (
                f"Scanning for {BLE_DEVICE_NAME} "
                f"(timeout {BLE_SCAN_TIMEOUT}s)..."
            )
            print(scan_message, flush=True)
            self._ui(
                self._show_scan_status,
                scan_message,
            )
            try:
                discovered = await BleakScanner.discover(
                    timeout=BLE_SCAN_TIMEOUT,
                    return_adv=True,
                )
            except (BleakError, OSError) as exc:
                print(
                    f"BLE scan failed: {exc}; retrying in "
                    f"{BLE_RETRY_DELAY} seconds...",
                    flush=True,
                )
                await asyncio.sleep(BLE_RETRY_DELAY)
                continue

            for device, advertisement in discovered.values():
                name = device.name or advertisement.local_name or ""
                if name != BLE_DEVICE_NAME:
                    continue

                self.device_address = device.address
                self.device_name = name
                print(
                    f"Auto-selected {name} {device.address} "
                    f"(RSSI {advertisement.rssi} dBm)",
                    flush=True,
                )
                self._ui(
                    self._show_scan_status,
                    f"Connecting to {name} ({device.address})...",
                )
                return

            print(
                f"{BLE_DEVICE_NAME} not found; retrying in "
                f"{BLE_RETRY_DELAY} seconds...",
                flush=True,
            )
            await asyncio.sleep(BLE_RETRY_DELAY)

    def _show_scan_status(self, message):
        if self.recording_state == "ready" and not self.protocol_ready:
            self.status_label.config(text=message, fg="#8B6508")
    # =========================
    # BLE time transfer
    # =========================
    def build_datetime_cmd(self) -> bytes:
        """
        55 03 06 YY MM DD HH mm SS AA
        """
        return build_datetime_command(datetime.now())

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

    async def _one_exchange(self, burst_id):
        """Perform one correlated SY01/SR01 clock exchange."""
        sync_id = self.next_sync_id & 0xFFFF
        self.next_sync_id += 1
        future = self.ble_loop.create_future()
        self.pending_sync[sync_id] = future
        p1 = time.perf_counter_ns()
        try:
            await self.client.write_gatt_char(
                self.RX_UUID,
                build_sync_request(sync_id),
                response=False,
            )
            m2_raw, m3_raw, p4 = await asyncio.wait_for(
                future,
                self.sync_config.response_timeout_ms / 1000,
            )
            m2, m3 = self._unwrap_sync_response_ticks(m2_raw, m3_raw, p4)
            return SyncObservation(sync_id, p1, m2, m3, p4, burst_id)
        finally:
            self.pending_sync.pop(sync_id, None)

    def _unwrap_sync_response_ticks(self, m2_raw, m3_raw, response_perf_ns):
        """Place SR01 ticks in the shared epoch despite callback scheduling."""
        if not 0 <= m3_raw < 1 << 24:
            raise AmbiguousTickGap("Sync response contains a non-24-bit tick")
        projection_perf_ns = response_perf_ns
        if self.tick_unwrapper.latest_host_ns is not None:
            projection_perf_ns = max(
                projection_perf_ns,
                self.tick_unwrapper.latest_host_ns,
            )
        m2 = self.tick_unwrapper.project(m2_raw, projection_perf_ns)
        service_ticks = (m3_raw - m2_raw) & ((1 << 24) - 1)
        if service_ticks >= 1 << 23:
            raise AmbiguousTickGap("Sync response tick interval is ambiguous")
        m3 = m2 + service_ticks
        if m3 > self.tick_unwrapper.latest:
            self.tick_unwrapper.latest = m3
            self.tick_unwrapper.latest_host_ns = projection_perf_ns
        return m2, m3

    async def run_sync_burst(self, client, count, burst_id, progress=None):
        """Collect the successful exchanges from one serialized sync burst."""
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
                    print(f"Sync exchange {index + 1}/{count}: {exc}", flush=True)
                if progress is not None:
                    self._ui(progress, index + 1, count)
                if index + 1 < count:
                    await asyncio.sleep(
                        self.sync_config.exchange_interval_ms / 1000
                    )
        return completed

    def _show_initial_sync_progress(self, done, total):
        if not self.clock_sync_ready:
            self.status_label.config(
                text=f"Synchronizing device clock ({done}/{total})...",
                fg="#8B6508",
            )

    async def _establish_initial_sync(self, client):
        """Fit the initial device-to-PC clock model before recording."""
        self.clock_sync_ready = False
        self.observations = []
        burst_id = self.next_burst_id
        self.next_burst_id += 1
        observed = await self.run_sync_burst(
            client,
            self.sync_config.initial_exchanges,
            burst_id,
            self._show_initial_sync_progress,
        )
        fit = fit_clock(
            observed,
            self.sync_config.lowest_rtt_fraction,
            self.sync_config.sensor_tick_hz,
        )
        if fit.accepted_count < self.sync_config.minimum_initial_accepted:
            raise ValueError(
                f"Only {fit.accepted_count} accepted clock exchanges"
            )
        before_ns = time.perf_counter_ns()
        epoch_ns = time.time_ns()
        after_ns = time.perf_counter_ns()
        self.observations = observed
        self.epoch_anchor = (epoch_ns, (before_ns + after_ns) // 2)
        self.clock_sync_ready = True
        print(
            "Initial clock sync ready: "
            f"accepted {fit.accepted_count}, skew {fit.skew_ppm:.1f} ppm",
            flush=True,
        )
        self._ui(self._clock_sync_ready)
        return fit

    async def _background_sync_loop(self):
        """Refine the clock-rate estimate while a recording is active."""
        try:
            while self.recording_state == "recording" and self.client is not None:
                await asyncio.sleep(self.sync_config.background_interval_s)
                if self.recording_state != "recording" or self.client is None:
                    break
                burst_id = self.next_burst_id
                self.next_burst_id += 1
                observed = await self.run_sync_burst(
                    self.client,
                    self.sync_config.background_exchanges,
                    burst_id,
                )
                self.observations.extend(observed)
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError) as exc:
            print(f"Background clock sync: {exc}", flush=True)

    async def _warmup_sync_loop(self, client):
        """Use the ten-second waveform warm-up to collect clock observations."""
        try:
            while (
                self.recording_state == "ready"
                and self.client is client
                and self.filter_ready_sample_index is None
            ):
                await asyncio.sleep(self.sync_config.background_interval_s)
                if (
                    self.recording_state != "ready"
                    or self.client is not client
                    or self.filter_ready_sample_index is not None
                ):
                    break
                burst_id = self.next_burst_id
                self.next_burst_id += 1
                observed = await self.run_sync_burst(
                    client,
                    self.sync_config.background_exchanges,
                    burst_id,
                )
                self.observations.extend(observed)
                print(
                    "Warm-up clock sync: "
                    f"received {len(observed)}/{self.sync_config.background_exchanges}",
                    flush=True,
                )
        except asyncio.CancelledError:
            raise
        except (ConnectionError, OSError) as exc:
            print(f"Warm-up clock sync: {exc}", flush=True)

    async def _final_sync(self, stop_time, state_error):
        """Collect endpoint observations, then finalize from the Tk thread."""
        try:
            if self.client is not None and self.clock_sync_ready:
                burst_id = self.next_burst_id
                self.next_burst_id += 1
                observed = await self.run_sync_burst(
                    self.client,
                    self.sync_config.final_exchanges,
                    burst_id,
                )
                self.observations.extend(observed)
        except (ConnectionError, OSError) as exc:
            print(f"Final clock sync fallback: {exc}", flush=True)
        self._ui(self._finish_stop, stop_time, state_error)

    async def ble_task(self):
        while not self.exit_flag:
            try:
                connect_message = (
                    f"Connecting to {self.device_name} "
                    f"({self.device_address})..."
                )
                print(connect_message, flush=True)
                self._ui(self._show_scan_status, connect_message)
                async with BleakClient(self.device_address) as client:
                    self.client = client
                    self.tick_unwrapper = TickUnwrapper(self.sync_config.sensor_tick_hz)
                    self.last_sensor_tick = None
                    self.last_counter = None
                    self.stream_parser.reset()
                    self.protocol_ready = False
                    self.clock_sync_ready = False
                    self.observations = []
                    self.epoch_anchor = None
                    self.exg_samples_received = 0
                    self.filter_ready_sample_index = None
                    # The development firmware resets its RTC/sample counter
                    # when it accepts the legacy calendar command.  Send that
                    # command before subscribing, otherwise a few pre-reset
                    # TS01 frames establish the wrong tick epoch and the first
                    # post-reset frame is (correctly) rejected as a clock jump.
                    await self._write_cmd_safe(client, self.build_datetime_cmd(), prefer_response=True)
                    # A GATT write response only acknowledges the attribute
                    # write.  Firmware applies the command asynchronously, so
                    # wait out the reset before accepting the first TS01 epoch.
                    await asyncio.sleep(POST_DATETIME_SETTLE_SECONDS)
                    await client.start_notify(self.TX_UUID, self.notify_handler)
                    print(
                        f"Connected to {self.device_name}; waiting for "
                        "a compatible TS01 stream and synchronizing clocks...",
                        flush=True,
                    )
                    await self._establish_initial_sync(client)
                    self.warmup_task = asyncio.create_task(
                        self._warmup_sync_loop(client)
                    )

                    while not self.exit_flag:
                        await asyncio.sleep(1)
            except Exception as exc:
                if not self.exit_flag:
                    print(
                        f"BLE connection failed: {exc}; retrying in 1 second...",
                        flush=True,
                    )
            finally:
                if self.warmup_task is not None:
                    self.warmup_task.cancel()
                    self.warmup_task = None
                self.client = None
                self.clock_sync_ready = False
                for future in self.pending_sync.values():
                    if not future.done():
                        future.set_exception(ConnectionError("BLE disconnected"))
                self.pending_sync.clear()
                self._ui(self._connection_lost)
            if not self.exit_flag:
                await asyncio.sleep(1)

    def _connection_lost(self):
        self.protocol_ready = False
        self.clock_sync_ready = False
        self.record_button.config(state=tk.DISABLED)
        if self.recording_state == "recording":
            self.stop_recording()
        elif self.recording_state == "ready":
            self.status_label.config(text="BLE disconnected", fg="#B00020")

    def _clock_lost(self):
        self.clock_sync_ready = False
        if self.recording_state == "recording":
            self.stop_recording()
        else:
            self.status_label.config(text="RTC epoch ambiguous; waiting for a new stream",
                                     fg="#B00020")

    def notify_handler(self, sender, data: bytearray):
        received_perf_ns = time.perf_counter_ns()
        with self.capture_lock:
            messages = self.stream_parser.feed(data, received_perf_ns)
            for message in messages:
                if isinstance(message, SyncResponse):
                    future = self.pending_sync.get(message.sync_id)
                    if future is not None and not future.done():
                        def complete_response(
                            pending=future,
                            response=message,
                        ):
                            if not pending.done():
                                pending.set_result((
                                    response.m2,
                                    response.m3,
                                    response.received_perf_ns,
                                ))

                        self.ble_loop.call_soon_threadsafe(complete_response)
                    continue
                if not isinstance(message, DataFrame):
                    continue
                pkt = np.frombuffer(message.payload, dtype=np.uint8)
                out = decode_232_packet(pkt)
                if out is None:
                    continue
                try:
                    sample_ticks = expand_packet_ticks(out.first_tick, out.last_tick,
                                                       out.counters, self.tick_unwrapper,
                                                       message.received_perf_ns)
                except AmbiguousTickGap as exc:
                    print(f"Invalid packet time: {exc}")
                    self.capture_active = False
                    self.protocol_ready = False
                    self.tick_unwrapper = TickUnwrapper(self.sync_config.sensor_tick_hz)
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
                self.data_queue.put(
                    (out.exg, sample_ticks, self.capture_active)
                )

    def _stream_ready(self):
        if self.recording_state == "ready" and self.client is not None:
            if not self.window_visible:
                self.root.deiconify()
                self.root.lift()
                self.window_visible = True
            self._refresh_recording_readiness()

    def _clock_sync_ready(self):
        self._refresh_recording_readiness()

    def _filter_calibration_ready(self):
        if self.filter_ready_sample_index is not None:
            print(
                f"Waveform/time warm-up ready: {WIN_EXG} samples, "
                f"{len(getattr(self, 'observations', []))} clock exchanges",
                flush=True,
            )
        self._refresh_recording_readiness()

    def _refresh_recording_readiness(self):
        if (
            getattr(self, "recording_state", None) == "ready"
            and getattr(self, "client", None) is not None
            and getattr(self, "protocol_ready", False)
        ):
            if not self.clock_sync_ready:
                self.record_button.config(state=tk.DISABLED)
                self.status_label.config(
                    text="Synchronizing device clock...",
                    fg="#8B6508",
                )
            elif self.filter_ready_sample_index is None:
                self.record_button.config(state=tk.DISABLED)
                self.status_label.config(
                    text="Collecting 10-second waveform/time calibration...",
                    fg="#8B6508",
                )
            else:
                self.record_button.config(state=tk.NORMAL)
                self.status_label.config(
                    text="Ready (waveform and clock synchronized)",
                    fg="#006400",
                )

# =====================================================
if __name__ == "__main__":
    BLESensor().start()
