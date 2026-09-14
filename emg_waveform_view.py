"""OpenCV-based live EMG waveform display with synchronization markers."""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np


WINDOW_NAME = "Live EMG waveform and synchronization markers"


@dataclass(frozen=True)
class WaveformMarker:
    time_s: float
    label: str
    color: tuple[int, int, int]


class EMGWaveformView:
    """Render recent enabled EMG channels and timestamped event markers."""

    COLORS = (
        (80, 255, 80),
        (255, 180, 60),
        (255, 80, 220),
        (80, 220, 255),
    )
    MARKER_COLORS = {
        "calibration": (0, 220, 255),
        "sync": (255, 220, 60),
        "emg_sync": (255, 80, 220),
        "open": (60, 230, 60),
        "fist": (60, 80, 255),
        "error": (40, 40, 255),
    }

    def __init__(
        self,
        channel_names: tuple[str, ...],
        enabled_inputs: tuple[bool, ...],
        *,
        window_seconds: float = 12.0,
        width: int = 1200,
        height: int = 620,
    ) -> None:
        if len(channel_names) != len(enabled_inputs):
            raise ValueError("channel_names and enabled_inputs must have equal length")
        self.channel_names = channel_names
        self.enabled_inputs = enabled_inputs
        self.enabled_indices = [index for index, enabled in enumerate(enabled_inputs) if enabled]
        if not self.enabled_indices:
            raise ValueError("at least one EMG input must be enabled")
        self.window_seconds = float(window_seconds)
        self.width = int(width)
        self.height = int(height)
        self.markers: list[WaveformMarker] = []
        self.note = ""

    def reset(self, note: str = "") -> None:
        self.markers.clear()
        self.note = note

    def add_marker(
        self,
        time_s: float,
        label: str,
        color: tuple[int, int, int],
    ) -> None:
        marker = WaveformMarker(max(0.0, float(time_s)), label, color)
        if not any(
            existing.label == marker.label and abs(existing.time_s - marker.time_s) < 1e-6
            for existing in self.markers
        ):
            self.markers.append(marker)

    def compose_frame(
        self,
        times: np.ndarray,
        channels: np.ndarray,
        *,
        status: str,
    ) -> np.ndarray:
        times = np.asarray(times, dtype=float)
        channels = np.asarray(channels, dtype=float)
        if times.ndim != 1 or channels.ndim != 2 or len(times) != len(channels):
            raise ValueError("waveform times/channels must have matching sample rows")
        if channels.shape[1] != len(self.channel_names):
            raise ValueError("waveform channel count does not match channel_names")

        canvas = np.full((self.height, self.width, 3), 18, dtype=np.uint8)
        left, right, top, bottom = 85, self.width - 25, 75, self.height - 55
        plot_width = right - left
        plot_height = bottom - top
        latest_time = float(times[-1]) if len(times) else 0.0
        view_end = max(self.window_seconds, latest_time)
        view_start = max(0.0, view_end - self.window_seconds)

        cv2.putText(canvas, status, (20, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.72, (245, 245, 245), 2)
        if self.note:
            cv2.putText(canvas, self.note, (20, 58), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (170, 210, 255), 1)

        for second in np.arange(np.ceil(view_start), view_end + 0.001, 1.0):
            x = left + int((second - view_start) / self.window_seconds * plot_width)
            cv2.line(canvas, (x, top), (x, bottom), (48, 48, 48), 1)
            cv2.putText(
                canvas,
                f"{second:.0f}s",
                (x - 12, bottom + 24),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.42,
                (165, 165, 165),
                1,
            )

        visible = (times >= view_start) & (times <= view_end)
        visible_times = times[visible]
        channel_height = plot_height / len(self.enabled_indices)
        for plot_index, channel_index in enumerate(self.enabled_indices):
            band_top = top + int(plot_index * channel_height)
            band_bottom = top + int((plot_index + 1) * channel_height)
            center_y = (band_top + band_bottom) // 2
            cv2.line(canvas, (left, center_y), (right, center_y), (75, 75, 75), 1)
            values = channels[visible, channel_index]
            if len(values):
                centered = values - float(np.median(values))
                finite = np.abs(centered[np.isfinite(centered)])
                scale = max(50e-6, float(np.quantile(finite, 0.99)) if len(finite) else 50e-6)
                scale *= 1.15
                x_pixels = left + np.asarray(
                    (visible_times - view_start) / self.window_seconds * plot_width,
                    dtype=np.int32,
                )
                half_height = max(10, int(channel_height * 0.40))
                y_pixels = center_y - np.asarray(
                    np.clip(centered / scale, -1.0, 1.0) * half_height,
                    dtype=np.int32,
                )
                points = np.column_stack((x_pixels, y_pixels)).reshape(-1, 1, 2)
                if len(points) >= 2:
                    cv2.polylines(
                        canvas,
                        [points],
                        False,
                        self.COLORS[channel_index % len(self.COLORS)],
                        1,
                        cv2.LINE_AA,
                    )
                scale_uv = scale * 1e6
            else:
                scale_uv = 50.0
            cv2.putText(
                canvas,
                f"{self.channel_names[channel_index]} +/-{scale_uv:.0f}uV",
                (5, center_y + 5),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.42,
                self.COLORS[channel_index % len(self.COLORS)],
                1,
            )

        visible_markers = [
            marker for marker in sorted(self.markers, key=lambda item: item.time_s)
            if view_start <= marker.time_s <= view_end
        ]
        for marker_index, marker in enumerate(visible_markers):
            x = left + int((marker.time_s - view_start) / self.window_seconds * plot_width)
            cv2.line(canvas, (x, top), (x, bottom), marker.color, 2)
            label_y = top + 18 + (marker_index % 4) * 18
            cv2.putText(
                canvas,
                marker.label,
                (min(x + 4, right - 150), label_y),
                cv2.FONT_HERSHEY_SIMPLEX,
                0.43,
                marker.color,
                1,
                cv2.LINE_AA,
            )

        cv2.rectangle(canvas, (left, top), (right, bottom), (115, 115, 115), 1)
        cv2.putText(
            canvas,
            "DC removed for display only; saved CSV remains raw",
            (left, self.height - 15),
            cv2.FONT_HERSHEY_SIMPLEX,
            0.45,
            (150, 150, 150),
            1,
        )
        return canvas

    def show(self, times: np.ndarray, channels: np.ndarray, *, status: str) -> None:
        cv2.imshow(WINDOW_NAME, self.compose_frame(times, channels, status=status))
