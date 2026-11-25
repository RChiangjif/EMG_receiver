"""Plot rise and sit ERPs (CH1–CH4 overlaid) from recorded sessions.

Epochs come from the preprocessing page's [-1, +4] s windows after the
zero-phase 4–40 Hz bandpass, so deleted labels stay excluded here too.
With ``--signal rms`` the epochs are the page's trailing 0.1 s RMS of that
filtered signal instead. Stairs sessions (bend-knee label mode) name the two
events step up / step down; with both events present a side-by-side figure on
a shared y axis is written as well. The receiver calls ``run`` with the RMS
signal after each recording and each deleted epoch (see ``erp_figures``).
"""

from __future__ import annotations

import argparse
import csv
from pathlib import Path
from typing import Callable

import numpy as np

from demo_model.preprocessing import SAMPLE_RATE
from emg_receiver.body_labels import BEND_KNEE_TO_STAND, LABEL_MODES, SIT_TO_STAND
from emg_receiver.preprocessing_view import (
    CHANNELS, ERP_BAND_HZ, FEATURE_WINDOW_SECONDS, RISE, SIT, WINDOW_END_NS, WINDOW_START_NS,
    PreprocessingViewService,
)
from emg_receiver.review import ReviewService


PIPELINE = "erp_bandpass"
SIGNALS = ("bandpass", "rms")
# Per label mode: file stem, figure title, and how t = 0 was chosen.
EVENT_NAMES = {
    SIT_TO_STAND: {
        RISE: ("rise", "Sit-to-stand (rise)", "min hip angle"),
        SIT: ("sit", "Stand-to-sit (sit)", f"hip < {LABEL_MODES[SIT_TO_STAND]['lowering']['onset_hip_degrees']:g}°"),
    },
    BEND_KNEE_TO_STAND: {
        RISE: ("step_up", "Step up (stairs)", "min knee angle"),
        SIT: ("step_down", "Step down (stairs)",
              f"hip < {LABEL_MODES[BEND_KNEE_TO_STAND]['lowering']['onset_hip_degrees']:g}°"),
    },
}
MIXED_EVENT_NAMES = {RISE: ("rise", "Rise / step up", "onset"), SIT: ("sit", "Sit / step down", "onset")}
# Validated categorical slots 1–4 (light surface); the legend and CSV table carry identity.
CHANNEL_COLORS = {"CH1": "#257de0", "CH2": "#f47230", "CH3": "#00b894", "CH4": "#f2a600"}
TEXT_PRIMARY = "#191919"
TEXT_SECONDARY = "#666666"
GRID = "#e6e6e6"


def time_grid(start_s: float, end_s: float, sample_rate: int = SAMPLE_RATE) -> np.ndarray:
    return np.arange(round(start_s * sample_rate), round(end_s * sample_rate) + 1) / sample_rate


def _window_values(window: dict, signal: str) -> dict:
    return window["channels"] if signal == "bandpass" else window["features"][signal]


def epoch_array(
    windows: list[dict], grid: np.ndarray, sample_rate: int = SAMPLE_RATE, signal: str = "bandpass",
) -> np.ndarray:
    """[epochs, channels, time] resampled onto ``grid``; incomplete epochs are dropped."""
    tolerance = 1.5 / sample_rate
    epochs = []
    for window in windows:
        times = np.asarray(window["time_s"], dtype=np.float64)
        if len(times) < 2 or times[0] > grid[0] + tolerance or times[-1] < grid[-1] - tolerance:
            continue
        source = _window_values(window, signal)
        values = np.asarray([
            [np.nan if value is None else value for value in source[channel]]
            for channel in CHANNELS
        ], dtype=np.float64)
        if not np.isfinite(values).all():
            continue
        epochs.append([np.interp(grid, times, row) for row in values])
    return np.asarray(epochs, dtype=np.float64).reshape(len(epochs), len(CHANNELS), len(grid))


def erp(epochs: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Mean and standard error across epochs, per channel and time point."""
    mean = epochs.mean(axis=0)
    if len(epochs) < 2:
        return mean, np.zeros_like(mean)
    return mean, epochs.std(axis=0, ddof=1) / np.sqrt(len(epochs))


def collect_windows(
    service: PreprocessingViewService, session_keys: list[str], event: str,
    log: Callable[[str], None] = print,
) -> tuple[list[dict], set[str]]:
    """All windows of ``event`` across sessions, plus the sessions' label modes.

    Two state flips can share one onset; that is the same epoch, so it counts once.
    """
    windows, modes, seen = [], set(), set()
    for key in session_keys:
        payload = service.load_session(key, pipeline=PIPELINE, event=event)
        for window in payload["windows"]:
            if (key, window["timestamp_ns"]) in seen:
                log(f"{event}: {key} label {window['event_index']} repeats t = {window['timestamp_ns']} ns, counted once")
                continue
            seen.add((key, window["timestamp_ns"]))
            windows.append(window)
        modes.add(payload["label_mode"])
    return windows, modes


def event_names(event: str, modes: set[str]) -> tuple[str, str, str]:
    return EVENT_NAMES[modes.pop()][event] if len(modes) == 1 else MIXED_EVENT_NAMES[event]


def write_csv(path: Path, grid: np.ndarray, mean: np.ndarray, sem: np.ndarray) -> None:
    with path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(["time_s", *(f"{channel}_{stat}_mV" for channel in CHANNELS for stat in ("mean", "sem"))])
        for index, seconds in enumerate(grid):
            writer.writerow([
                f"{seconds:.3f}",
                *(f"{value * 1000:.6g}" for channel in range(len(CHANNELS))
                  for value in (mean[channel, index], sem[channel, index])),
            ])


def _draw_axes(axes, grid, mean, sem, *, ylim, onset: str, ylabel: str | None) -> None:
    axes.axhline(0, color=GRID, linewidth=1, zorder=0)
    axes.axvline(0, color=TEXT_PRIMARY, linewidth=1, zorder=1)
    axes.text(0, 1.01, f"t = 0 · {onset}", transform=axes.get_xaxis_transform(),
              ha="center", va="bottom", fontsize=8, color=TEXT_PRIMARY)
    for index, channel in enumerate(CHANNELS):
        color = CHANNEL_COLORS[channel]
        values, error = mean[index] * 1000, sem[index] * 1000
        axes.fill_between(grid, values - error, values + error, color=color, alpha=0.14, linewidth=0, zorder=2)
        axes.plot(grid, values, color=color, linewidth=1.4, label=channel, zorder=3)
    axes.set_xlim(grid[0], grid[-1])
    axes.set_ylim(*ylim)
    axes.set_xlabel("Time from onset (s)", color=TEXT_SECONDARY)
    if ylabel:
        axes.set_ylabel(ylabel, color=TEXT_SECONDARY)
    axes.tick_params(colors=TEXT_SECONDARY, labelsize=8)
    axes.grid(axis="y", color=GRID, linewidth=0.6)
    for side in ("top", "right"):
        axes.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        axes.spines[side].set_color(GRID)


def _pyplot():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    return plt


def plot_erp(
    path: Path, grid: np.ndarray, mean: np.ndarray, sem: np.ndarray, *,
    title: str, subtitle: str, ylim: tuple[float, float], onset: str = "onset", ylabel: str = "Amplitude (mV)",
) -> None:
    plt = _pyplot()
    figure, axes = plt.subplots(figsize=(10, 4.8), dpi=150)
    figure.subplots_adjust(left=0.08, right=0.97, top=0.8, bottom=0.13)
    _draw_axes(axes, grid, mean, sem, ylim=ylim, onset=onset, ylabel=ylabel)
    axes.legend(loc="lower left", bbox_to_anchor=(0, 1.06), ncol=len(CHANNELS), frameon=False,
                fontsize=8, handlelength=1.6, borderaxespad=0)
    figure.text(0.08, 0.95, title, fontsize=12, fontweight="bold", color=TEXT_PRIMARY)
    figure.text(0.08, 0.905, subtitle, fontsize=8, color=TEXT_SECONDARY)
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path)
    plt.close(figure)


def plot_side_by_side(
    path: Path, grid: np.ndarray, panels: list[tuple[str, str, np.ndarray, np.ndarray]], *,
    title: str, subtitle: str, ylim: tuple[float, float], ylabel: str,
) -> None:
    """One panel per event, left to right, on a shared y axis."""
    plt = _pyplot()
    figure, axes = plt.subplots(1, len(panels), figsize=(15, 4.8), dpi=150, sharey=True)
    figure.subplots_adjust(left=0.055, right=0.985, top=0.72, bottom=0.13, wspace=0.08)
    for index, (axis, (panel_title, onset, mean, sem)) in enumerate(zip(np.atleast_1d(axes), panels)):
        _draw_axes(axis, grid, mean, sem, ylim=ylim, onset=onset, ylabel=ylabel if index == 0 else None)
        axis.set_title(panel_title, loc="left", fontsize=10, color=TEXT_PRIMARY, pad=16)
    np.atleast_1d(axes)[0].legend(
        loc="lower left", bbox_to_anchor=(0, 1.14), ncol=len(CHANNELS), frameon=False,
        fontsize=8, handlelength=1.6, borderaxespad=0,
    )
    figure.text(0.055, 0.95, title, fontsize=12, fontweight="bold", color=TEXT_PRIMARY)
    figure.text(0.055, 0.91, subtitle, fontsize=8, color=TEXT_SECONDARY)
    path.parent.mkdir(parents=True, exist_ok=True)
    figure.savefig(path)
    plt.close(figure)


def run(
    sessions_dir: Path, session_keys: list[str], output_dir: Path, signal: str = "bandpass",
    log: Callable[[str], None] = print,
) -> dict[str, int]:
    service = PreprocessingViewService(ReviewService(sessions_dir))
    grid = time_grid(WINDOW_START_NS / 1e9, WINDOW_END_NS / 1e9)
    prefix = "erp_rms_" if signal == "rms" else "erp_"
    names, results = {}, {}
    for event in (RISE, SIT):
        windows, modes = collect_windows(service, session_keys, event, log)
        names[event] = event_names(event, modes)
        epochs = epoch_array(windows, grid, signal=signal)
        dropped = len(windows) - len(epochs)
        if dropped:
            log(f"{event}: dropped {dropped} epoch(s) not covering the whole window")
        if len(epochs):
            results[event] = (names[event], epochs, *erp(epochs))
        else:
            log(f"{event}: no epochs, figure skipped")
    # An event whose epochs were all deleted must not keep showing its previous figure.
    stale = [
        f"{prefix}{names[event][0]}.{suffix}"
        for event in (RISE, SIT) if event not in results for suffix in ("png", "csv")
    ]
    if len(results) < 2:
        stale.append(f"{prefix}{names[RISE][0]}_vs_{names[SIT][0]}.png")
    for name in stale:
        (output_dir / name).unlink(missing_ok=True)
    if not results:
        return {}
    peak = max(float(np.max(np.abs(mean) + sem)) for _, _, mean, sem in results.values()) * 1000 * 1.1 or 1.0
    ylim = (0.0, peak) if signal == "rms" else (-peak, peak)
    sessions = ", ".join(session_keys)
    low, high = ERP_BAND_HZ
    filtered = f"{low:g}–{high:g} Hz zero-phase Butterworth"
    if signal == "rms":
        method, kind, ylabel = f"{filtered} · trailing {FEATURE_WINDOW_SECONDS:g} s RMS", "RMS ERP", "RMS (mV)"
    else:
        method, kind, ylabel = filtered, "ERP", "Amplitude (mV)"
    for event, ((stem, name, onset), epochs, mean, sem) in results.items():
        plot_erp(
            output_dir / f"{prefix}{stem}.png", grid, mean, sem,
            title=f"{name} {kind} · CH1–CH4",
            subtitle=f"{sessions} · n = {len(epochs)} epochs · {method} · mean ± SEM",
            ylim=ylim, onset=onset, ylabel=ylabel,
        )
        write_csv(output_dir / f"{prefix}{stem}.csv", grid, mean, sem)
        log(f"{event}: {len(epochs)} epochs -> {output_dir / f'{prefix}{stem}.png'}")
    if len(results) == 2:
        (up, up_name, _), (down, down_name, _) = (results[RISE][0], results[SIT][0])
        plot_side_by_side(
            output_dir / f"{prefix}{up}_vs_{down}.png", grid,
            [(f"{name} · n = {len(epochs)}", onset, mean, sem)
             for (_, name, onset), epochs, mean, sem in (results[RISE], results[SIT])],
            title=f"{kind} · CH1–CH4 · {up_name} vs {down_name}",
            subtitle=f"{sessions} · {method} · mean ± SEM · shared y axis",
            ylim=ylim, ylabel=ylabel,
        )
    return {event: len(epochs) for event, (_, epochs, _, _) in results.items()}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("sessions", nargs="+", help="session keys (directory names)")
    parser.add_argument("--sessions-dir", type=Path, default=Path("sessions"))
    parser.add_argument(
        "--signal", choices=SIGNALS, default="bandpass",
        help=f"bandpass: filtered waveform; rms: trailing {FEATURE_WINDOW_SECONDS:g} s RMS of it",
    )
    parser.add_argument(
        "--output-dir", type=Path,
        help="default: <sessions-dir>/<session>/analysis when one session is given",
    )
    args = parser.parse_args(argv)
    output_dir = args.output_dir
    if output_dir is None:
        if len(args.sessions) != 1:
            parser.error("--output-dir is required with more than one session")
        output_dir = args.sessions_dir / args.sessions[0] / "analysis"
    return 0 if run(args.sessions_dir, args.sessions, output_dir, args.signal) else 1


if __name__ == "__main__":
    raise SystemExit(main())
