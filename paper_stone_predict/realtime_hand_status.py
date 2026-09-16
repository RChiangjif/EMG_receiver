"""Real-time BLE CH1 paper/stone prediction with waveform and state timeline."""

from __future__ import annotations

import argparse
import asyncio
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import queue
import signal
import sys
import threading

if sys.platform == "win32":
    # Bleak's WinRT backend and Tk need the single-threaded apartment setup.
    sys.coinit_flags = 0
    from bleak.backends.winrt.util import allow_sta

    allow_sta()

from bleak import BleakClient, BleakScanner
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.colors import BoundaryNorm, ListedColormap
from matplotlib.patches import Patch
import matplotlib.pyplot as plt
import numpy as np
from scipy.signal import butter, filtfilt
import tkinter as tk

from hand_model import LABELS, SAMPLE_RATE, WINDOW_SAMPLES, HandStateModel


PACKET_LENGTH = 232
ACC_SAMPLE_RATE = 50
BUFFER_SECONDS = 10
DISPLAY_SECONDS = 5
EXG_BUFFER_SAMPLES = SAMPLE_RATE * BUFFER_SECONDS
ACC_BUFFER_SAMPLES = ACC_SAMPLE_RATE * BUFFER_SECONDS
PREDICTION_HOP_SAMPLES = int(0.20 * SAMPLE_RATE)
TIMELINE_SAMPLES = BUFFER_SECONDS * SAMPLE_RATE // PREDICTION_HOP_SAMPLES
EXG_Y_LIMITS = (-4.5e-4, 4.5e-4)
ACC_Y_LIMITS = (-2000, 2000)

DEFAULT_DEVICE_NAME = "EXG_34DA4082"
DEFAULT_MODEL_PATH = Path(__file__).resolve().parent / "model" / "hand_state_model.npz"
SCAN_TIMEOUT_SECONDS = 8.0
RETRY_DELAY_SECONDS = 2.0
RX_UUID = "6E400002-B5A3-F393-E0A9-E50E24DCCA9E"
TX_UUID = "6E400003-B5A3-F393-E0A9-E50E24DCCA9E"

_DISPLAY_FILTER_B, _DISPLAY_FILTER_A = butter(
    4,
    [0.5 / (0.5 * SAMPLE_RATE), 40.0 / (0.5 * SAMPLE_RATE)],
    btype="band",
)


def decode_packet(
    packet: bytes | bytearray | np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Decode a board packet into CH1, sample IDs, and three-axis ACC."""
    if isinstance(packet, np.ndarray):
        raw_packet = np.asarray(packet, dtype=np.uint8)
    else:
        raw_packet = np.frombuffer(packet, dtype=np.uint8)
    if raw_packet.shape != (PACKET_LENGTH,):
        raise ValueError(
            f"expected a {PACKET_LENGTH}-byte packet, got {len(raw_packet)} bytes"
        )
    if not (
        raw_packet[1] == 0xDE
        and raw_packet[-4] == 0xEF
        and raw_packet[-3] == 0xBE
    ):
        raise ValueError("invalid EXG packet markers")

    offset = 2
    acceleration = np.column_stack(
        [
            np.frombuffer(
                raw_packet[offset + axis * 6 : offset + (axis + 1) * 6].tobytes(),
                dtype="<i2",
            )
            for axis in range(3)
        ]
    )
    offset += 18

    # Only CH1 is decoded. CH2-CH4 occupy the rest of the packet but have no
    # physical input in this setup and are deliberately ignored everywhere.
    channel_bytes = raw_packet[offset : offset + 13 * 4].reshape(13, 4).astype(np.int64)
    sample_ids = channel_bytes[:, 3].astype(np.uint8)
    values = (
        channel_bytes[:, 2] * (16**4)
        + channel_bytes[:, 1] * (16**2)
        + channel_bytes[:, 0]
    )
    values[values >= (16**6) // 2] -= 16**6
    ch1 = values * 4.5 / 24 / (2**23)
    return ch1, sample_ids, acceleration


@dataclass(frozen=True)
class Prediction:
    sample_time_s: float
    state_id: int
    confidence: float
    probabilities: np.ndarray

    @property
    def state(self) -> str:
        return LABELS[self.state_id]


class StreamingClassifier:
    """Build exact one-second windows and stabilize five-Hz model output."""

    def __init__(self, model: HandStateModel) -> None:
        self.model = model
        self.buffer = np.zeros(WINDOW_SAMPLES, dtype=np.float64)
        self.write_index = 0
        self.sample_count = 0
        self.recent_probabilities: deque[np.ndarray] = deque(maxlen=3)
        self.current_state_id: int | None = None

    def reset(self) -> None:
        """Require a fresh one-second window after a BLE sample gap."""
        self.buffer.fill(0.0)
        self.write_index = 0
        self.sample_count = 0
        self.recent_probabilities.clear()
        self.current_state_id = None

    def push(self, ch1_samples: np.ndarray) -> list[Prediction]:
        predictions: list[Prediction] = []
        for sample in np.asarray(ch1_samples, dtype=np.float64):
            self.buffer[self.write_index] = sample
            self.write_index = (self.write_index + 1) % WINDOW_SAMPLES
            self.sample_count += 1
            if self.sample_count < WINDOW_SAMPLES:
                continue
            if (self.sample_count - WINDOW_SAMPLES) % PREDICTION_HOP_SAMPLES != 0:
                continue

            window = np.concatenate(
                (self.buffer[self.write_index :], self.buffer[: self.write_index])
            )
            raw_probabilities = self.model.predict_proba(window)
            self.recent_probabilities.append(raw_probabilities)
            probabilities = np.mean(self.recent_probabilities, axis=0)
            stone_probability = float(probabilities[1])

            if self.current_state_id is None:
                self.current_state_id = int(stone_probability >= 0.5)
            elif self.current_state_id == 0 and stone_probability >= 0.60:
                self.current_state_id = 1
            elif self.current_state_id == 1 and stone_probability <= 0.40:
                self.current_state_id = 0

            confidence = float(probabilities[self.current_state_id])
            predictions.append(
                Prediction(
                    sample_time_s=(self.sample_count - 1) / SAMPLE_RATE,
                    state_id=self.current_state_id,
                    confidence=confidence,
                    probabilities=probabilities.copy(),
                )
            )
        return predictions


class HandStatusMonitor:
    def __init__(
        self,
        model: HandStateModel,
        *,
        model_path: Path,
        device_name: str,
        scan_timeout: float,
    ) -> None:
        self.model = model
        self.model_path = model_path
        self.device_name = device_name
        self.scan_timeout = scan_timeout
        self.classifier = StreamingClassifier(model)

        self.exit_flag = False
        self.ble_connected = False
        self.window_visible = False
        self.ble_loop: asyncio.AbstractEventLoop | None = None
        self.ble_task_handle: asyncio.Task | None = None
        self.ble_thread: threading.Thread | None = None
        self.raw_buffer = bytearray()
        self.raw_buffer_lock = threading.Lock()
        self.data_queue: queue.Queue[
            tuple[np.ndarray, np.ndarray, np.ndarray]
        ] = queue.Queue()
        self.status_queue: queue.Queue[tuple[str, str]] = queue.Queue()

        self.exg_buffer = np.zeros(EXG_BUFFER_SAMPLES, dtype=np.float64)
        self.acc_buffer = np.zeros((3, ACC_BUFFER_SAMPLES), dtype=np.float64)
        self.exg_samples_received = 0
        self.acc_samples_received = 0
        self.timeline = np.full(TIMELINE_SAMPLES, -1, dtype=np.int8)
        self.last_sample_id: int | None = None

        self.root = tk.Tk()
        self.root.title("BLE CH1 Hand Status Monitor (paper / stone)")
        self.root.withdraw()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self._build_interface()
        self.after_id = self.root.after(40, self.update_view)

    def _build_interface(self) -> None:
        prediction_panel = tk.Frame(self.root, padx=10, pady=8)
        prediction_panel.pack(side=tk.TOP, fill=tk.X)
        tk.Label(prediction_panel, text="Hand state:").pack(side=tk.LEFT)
        self.state_label = tk.Label(
            prediction_panel,
            text="WAITING FOR 1 s OF CH1",
            font=("Arial", 24, "bold"),
            fg="#666666",
            padx=12,
        )
        self.state_label.pack(side=tk.LEFT)
        self.confidence_label = tk.Label(prediction_panel, text="")
        self.confidence_label.pack(side=tk.LEFT, padx=(8, 0))
        tk.Label(
            prediction_panel,
            text=f"Model: {self.model_path.name} | input: CH1 only",
            fg="#555555",
        ).pack(side=tk.RIGHT)

        self.figure, axes = plt.subplots(
            3,
            1,
            figsize=(11, 8),
            sharex=True,
            gridspec_kw={"height_ratios": (3.0, 2.0, 1.0)},
            squeeze=False,
        )
        self.exg_axis, self.acc_axis, self.timeline_axis = axes[:, 0]

        (self.exg_line,) = self.exg_axis.plot([], [], lw=1.2, color="#00FFAA")
        self.exg_axis.set_ylabel("CH1")
        self.exg_axis.set_ylim(EXG_Y_LIMITS)

        self.acc_lines = []
        for label, color in zip(
            ("ACC_X", "ACC_Y", "ACC_Z"),
            ("#FF6B6B", "#00FFAA", "#4D96FF"),
        ):
            (line,) = self.acc_axis.plot([], [], lw=1.0, label=label, color=color)
            self.acc_lines.append(line)
        self.acc_axis.set_ylabel("ACC (LSB)")
        self.acc_axis.set_ylim(ACC_Y_LIMITS)
        self.acc_axis.legend(loc="upper right")

        timeline_colormap = ListedColormap(("#555555", "#4D96FF", "#FF9F43"))
        timeline_normalizer = BoundaryNorm((-1.5, -0.5, 0.5, 1.5), 3)
        self.timeline_image = self.timeline_axis.imshow(
            self.timeline[None, :],
            extent=(-BUFFER_SECONDS, 0, 0, 1),
            aspect="auto",
            interpolation="nearest",
            cmap=timeline_colormap,
            norm=timeline_normalizer,
        )
        self.timeline_axis.set_ylabel("Hand")
        self.timeline_axis.set_yticks([])
        self.timeline_axis.set_xlabel("Time (sec)")
        self.timeline_axis.legend(
            handles=(
                Patch(facecolor="#4D96FF", label="PAPER"),
                Patch(facecolor="#FF9F43", label="STONE"),
            ),
            loc="upper right",
            ncol=2,
            fontsize=8,
        )

        for axis in (self.exg_axis, self.acc_axis, self.timeline_axis):
            axis.set_facecolor("#111111")
            axis.grid(color="#444444", linestyle="--", linewidth=0.5)
            axis.set_xlim(-DISPLAY_SECONDS, 0)
        self.figure.tight_layout()

        self.canvas = FigureCanvasTkAgg(self.figure, master=self.root)
        self.canvas.get_tk_widget().pack(fill=tk.BOTH, expand=True)
        self.connection_label = tk.Label(
            self.root,
            text="Ready",
            anchor="w",
            padx=8,
            pady=5,
        )
        self.connection_label.pack(side=tk.BOTTOM, fill=tk.X)

    def _append_packet(
        self,
        ch1: np.ndarray,
        sample_ids: np.ndarray,
        acceleration: np.ndarray,
    ) -> None:
        ch1_count = len(ch1)
        self.exg_buffer = np.roll(self.exg_buffer, -ch1_count)
        self.exg_buffer[-ch1_count:] = ch1
        self.exg_samples_received = min(
            EXG_BUFFER_SAMPLES, self.exg_samples_received + ch1_count
        )

        acc_count = len(acceleration)
        self.acc_buffer = np.roll(self.acc_buffer, -acc_count, axis=1)
        self.acc_buffer[:, -acc_count:] = acceleration.T
        self.acc_samples_received = min(
            ACC_BUFFER_SAMPLES, self.acc_samples_received + acc_count
        )

        counter_steps = np.diff(sample_ids.astype(np.int16)) % 250
        packet_has_gap = bool(np.any(counter_steps != 1))
        if self.last_sample_id is not None:
            packet_has_gap |= (int(sample_ids[0]) - self.last_sample_id) % 250 != 1
        self.last_sample_id = int(sample_ids[-1])
        if packet_has_gap:
            self.classifier.reset()
            self.state_label.config(text="WAITING AFTER SAMPLE GAP", fg="#666666")
            self.confidence_label.config(text="")

        for prediction in self.classifier.push(ch1):
            self.timeline = np.roll(self.timeline, -1)
            self.timeline[-1] = prediction.state_id
            if prediction.state_id == 0:
                foreground = "#1D5FA7"
            else:
                foreground = "#C76500"
            self.state_label.config(text=prediction.state.upper(), fg=foreground)
            self.confidence_label.config(text=f"confidence {prediction.confidence:.0%}")

    def update_view(self) -> None:
        try:
            if self.ble_connected and not self.window_visible:
                self.root.deiconify()
                self.root.lift()
                self.window_visible = True

            while True:
                try:
                    message, color = self.status_queue.get_nowait()
                except queue.Empty:
                    break
                self.connection_label.config(text=message, fg=color)

            received_data = False
            while True:
                try:
                    ch1, sample_ids, acceleration = self.data_queue.get_nowait()
                except queue.Empty:
                    break
                received_data = True
                self._append_packet(ch1, sample_ids, acceleration)

            if not received_data:
                return

            exg_start = EXG_BUFFER_SAMPLES - SAMPLE_RATE * DISPLAY_SECONDS
            exg_time = np.arange(-SAMPLE_RATE * DISPLAY_SECONDS, 0) / SAMPLE_RATE
            if self.exg_samples_received >= EXG_BUFFER_SAMPLES:
                displayed_ch1 = filtfilt(
                    _DISPLAY_FILTER_B,
                    _DISPLAY_FILTER_A,
                    self.exg_buffer,
                )
                displayed_ch1 -= np.mean(displayed_ch1)
                displayed_ch1 = displayed_ch1[exg_start:]
            else:
                displayed_ch1 = self.exg_buffer[exg_start:]
            self.exg_line.set_data(exg_time, displayed_ch1)

            acc_start = ACC_BUFFER_SAMPLES - ACC_SAMPLE_RATE * DISPLAY_SECONDS
            acc_time = np.arange(-ACC_SAMPLE_RATE * DISPLAY_SECONDS, 0) / ACC_SAMPLE_RATE
            for axis, line in enumerate(self.acc_lines):
                line.set_data(acc_time, self.acc_buffer[axis, acc_start:])

            self.timeline_image.set_data(self.timeline[None, :])
            self.canvas.draw_idle()
        finally:
            if not self.exit_flag:
                self.after_id = self.root.after(40, self.update_view)

    def report_status(self, message: str, *, error: bool = False) -> None:
        prefix = "BLE error" if error else "BLE"
        print(f"[{prefix}] {message}", file=sys.stderr if error else sys.stdout)
        self.status_queue.put(
            (f"{prefix}: {message}", "#B00020" if error else "#006400")
        )

    @staticmethod
    def _datetime_command() -> bytes:
        now = datetime.now()
        return bytes(
            (
                0x55,
                0x03,
                0x06,
                (now.year - 2000) & 0xFF,
                now.month,
                now.day,
                now.hour,
                now.minute,
                now.second,
                0xAA,
            )
        )

    @staticmethod
    async def _write_command(client: BleakClient, command: bytes) -> None:
        try:
            await client.write_gatt_char(RX_UUID, command, response=True)
        except Exception:
            await client.write_gatt_char(RX_UUID, command, response=False)

    def notification_handler(self, _sender, data: bytearray) -> None:
        with self.raw_buffer_lock:
            self.raw_buffer.extend(data)
            while len(self.raw_buffer) >= PACKET_LENGTH:
                packet = self.raw_buffer[:PACKET_LENGTH]
                del self.raw_buffer[:PACKET_LENGTH]
                try:
                    ch1, sample_ids, acceleration = decode_packet(packet)
                except ValueError as error:
                    self.report_status(str(error), error=True)
                    continue
                self.data_queue.put((ch1, sample_ids, acceleration))

    async def _ble_main(self) -> None:
        self.ble_loop = asyncio.get_running_loop()
        self.ble_task_handle = asyncio.current_task()
        try:
            while not self.exit_flag:
                try:
                    self.report_status(f"Scanning for {self.device_name}...")
                    devices = await BleakScanner.discover(timeout=self.scan_timeout)
                    device = next(
                        (
                            candidate
                            for candidate in devices
                            if candidate.name == self.device_name
                        ),
                        None,
                    )
                    if device is None:
                        self.report_status(
                            f"{self.device_name} not found; retrying in "
                            f"{RETRY_DELAY_SECONDS:g} seconds...",
                            error=True,
                        )
                        await asyncio.sleep(RETRY_DELAY_SECONDS)
                        continue

                    self.report_status(
                        f"Connecting to {device.name} ({device.address})..."
                    )
                    async with BleakClient(device.address) as client:
                        with self.raw_buffer_lock:
                            self.raw_buffer.clear()
                        await client.start_notify(TX_UUID, self.notification_handler)
                        await asyncio.sleep(0.2)
                        await self._write_command(client, self._datetime_command())
                        self.ble_connected = True
                        self.report_status(f"Connected to {device.name}")
                        while not self.exit_flag and client.is_connected:
                            await asyncio.sleep(0.2)
                        self.ble_connected = False
                        if not self.exit_flag:
                            self.report_status(
                                f"{device.name} disconnected; reconnecting...",
                                error=True,
                            )
                except asyncio.CancelledError:
                    raise
                except Exception as error:
                    self.ble_connected = False
                    message = str(error)
                    if "org.bluez" in message:
                        message = "BlueZ service or Bluetooth adapter is unavailable"
                    self.report_status(
                        f"{message}; retrying in {RETRY_DELAY_SECONDS:g} seconds...",
                        error=True,
                    )
                if not self.exit_flag:
                    await asyncio.sleep(RETRY_DELAY_SECONDS)
        finally:
            self.ble_connected = False
            self.ble_task_handle = None
            self.ble_loop = None

    def _run_ble_thread(self) -> None:
        try:
            asyncio.run(self._ble_main())
        except asyncio.CancelledError:
            pass

    def start(self) -> None:
        self.ble_thread = threading.Thread(
            target=self._run_ble_thread,
            name="hand-status-ble",
            daemon=True,
        )
        self.ble_thread.start()
        previous_handler = signal.getsignal(signal.SIGINT)
        signal.signal(signal.SIGINT, self._handle_sigint)
        try:
            self.root.mainloop()
        finally:
            signal.signal(signal.SIGINT, previous_handler)

    def _handle_sigint(self, _signum, _frame) -> None:
        self.on_close()

    def on_close(self) -> None:
        if self.exit_flag:
            return
        self.exit_flag = True
        if (
            self.ble_loop is not None
            and self.ble_task_handle is not None
            and not self.ble_task_handle.done()
        ):
            self.ble_loop.call_soon_threadsafe(self.ble_task_handle.cancel)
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
            self.ble_thread.join(timeout=3.0)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Display CH1/ACC and predict paper or stone in real time."
    )
    parser.add_argument("--model", type=Path, default=DEFAULT_MODEL_PATH)
    parser.add_argument("--device-name", default=DEFAULT_DEVICE_NAME)
    parser.add_argument("--scan-timeout", type=float, default=SCAN_TIMEOUT_SECONDS)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if args.scan_timeout <= 0.0:
        raise SystemExit("--scan-timeout must be positive")
    try:
        model = HandStateModel.load(args.model)
    except (OSError, ValueError, KeyError) as error:
        raise SystemExit(f"cannot load model: {error}") from error
    monitor = HandStatusMonitor(
        model,
        model_path=args.model,
        device_name=args.device_name,
        scan_timeout=args.scan_timeout,
    )
    monitor.start()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
