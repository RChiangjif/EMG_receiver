import csv

import numpy as np

from emg_receiver.preprocessing_view import CHANNELS, PreprocessingViewService
from emg_receiver.review import ReviewService
from emg_receiver.tools import plot_erp
from tests.web.test_preprocessing_api import EPOCH_NS, SECOND_NS, _sit_observations, write_rises, write_samples
from tests.web.test_review_api import _write_session


def _window(times, values):
    return {"time_s": list(times), "channels": {channel: list(values[index]) for index, channel in enumerate(CHANNELS)}}


def test_epochs_are_resampled_onto_the_window_grid_and_incomplete_ones_dropped():
    grid = plot_erp.time_grid(-1, 4)
    assert (len(grid), grid[0], grid[-1]) == (1251, -1.0, 4.0)
    times = np.arange(-1.002, 4.004, 0.004)
    ramp = np.vstack([times * (index + 1) for index in range(4)])
    short = _window(times[times < 3], ramp[:, times < 3])
    gap = _window(times, np.where(np.arange(len(times)) == 9, np.nan, ramp))
    gap["channels"]["CH2"] = [None if np.isnan(value) else value for value in gap["channels"]["CH2"]]
    epochs = plot_erp.epoch_array([_window(times, ramp), short, gap], grid)
    assert epochs.shape == (1, 4, len(grid))
    np.testing.assert_allclose(epochs[0, 2], grid * 3, atol=1e-12)


def test_erp_is_the_mean_with_standard_error_across_epochs():
    epochs = np.asarray([np.full((4, 3), 1.0), np.full((4, 3), 3.0)])
    mean, sem = plot_erp.erp(epochs)
    np.testing.assert_allclose(mean, 2.0)
    np.testing.assert_allclose(sem, np.sqrt(2) / np.sqrt(2))
    single_mean, single_sem = plot_erp.erp(epochs[:1])
    np.testing.assert_allclose(single_sem, 0.0)


def test_cli_writes_rise_and_sit_figures_with_matching_tables(tmp_path, monkeypatch):
    session = _write_session(tmp_path, "demo", "completed", EPOCH_NS)
    offsets = np.arange(2_501) * 4_000_000
    write_samples(session, offsets, np.random.default_rng(5).normal(scale=1e-4, size=(4, len(offsets))))
    write_rises(session, [3 * SECOND_NS])
    monkeypatch.setattr("emg_receiver.preprocessing_view.read_pose_observations", lambda *_: _sit_observations())
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "mpl"))
    assert plot_erp.main(["demo", "--sessions-dir", str(tmp_path)]) == 0
    output = session / "analysis"
    for event, count in (("rise", 1), ("sit", 2)):
        assert (output / f"erp_{event}.png").read_bytes().startswith(b"\x89PNG")
        with (output / f"erp_{event}.csv").open(newline="", encoding="utf-8") as source:
            rows = list(csv.DictReader(source))
        assert len(rows) == 1251
        assert rows[0]["time_s"] == "-1.000" and rows[-1]["time_s"] == "4.000"
        assert set(rows[0]) == {"time_s", *(f"{c}_{s}_mV" for c in CHANNELS for s in ("mean", "sem"))}


def test_rms_signal_uses_the_page_statistic_and_stairs_sessions_name_step_up_and_down(tmp_path, monkeypatch):
    import json

    from tests.web.test_preprocessing_api import _stairs_observations

    session = _write_session(tmp_path, "stairs", "completed", EPOCH_NS)
    manifest = json.loads((session / "session.json").read_text())
    manifest["settings"]["plugin_settings"] = {"mediapipe_body_state": {"label_mode": "bend_knee_to_stand"}}
    (session / "session.json").write_text(json.dumps(manifest))
    offsets = np.arange(2_501) * 4_000_000
    write_samples(session, offsets, np.random.default_rng(7).normal(scale=1e-4, size=(4, len(offsets))))
    write_rises(session, [4 * SECOND_NS])
    monkeypatch.setattr("emg_receiver.preprocessing_view.read_pose_observations", lambda *_: _stairs_observations())
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "mpl"))
    assert plot_erp.main(["stairs", "--sessions-dir", str(tmp_path), "--signal", "rms"]) == 0
    output = session / "analysis"
    assert sorted(path.name for path in output.iterdir()) == [
        "erp_rms_step_down.csv", "erp_rms_step_down.png", "erp_rms_step_up.csv", "erp_rms_step_up.png",
        "erp_rms_step_up_vs_step_down.png",
    ]
    with (output / "erp_rms_step_down.csv").open(newline="", encoding="utf-8") as source:
        rows = list(csv.DictReader(source))
    assert min(float(row["CH1_mean_mV"]) for row in rows) >= 0  # an RMS envelope, not the waveform


def test_rms_epochs_read_the_window_features():
    grid = plot_erp.time_grid(0, 0.008)
    window = {
        "time_s": [0, 0.004, 0.008],
        "channels": {channel: [-1, -1, -1] for channel in CHANNELS},
        "features": {"rms": {channel: [1, 2, 3] for channel in CHANNELS}},
    }
    np.testing.assert_allclose(plot_erp.epoch_array([window], grid, signal="rms")[0, 0], [1, 2, 3])
    np.testing.assert_allclose(plot_erp.epoch_array([window], grid)[0, 0], [-1, -1, -1])


def test_repeated_onsets_in_a_session_are_one_epoch(tmp_path):
    session = _write_session(tmp_path, "demo", "completed", EPOCH_NS)
    write_samples(session, np.arange(2_501) * 4_000_000, np.zeros((4, 2_501)))
    write_rises(session, [2 * SECOND_NS, 2 * SECOND_NS, 3 * SECOND_NS])
    service = PreprocessingViewService(ReviewService(tmp_path))
    windows, modes = plot_erp.collect_windows(service, ["demo"], "rise")
    assert [window["event_index"] for window in windows] == [1, 3]
    assert modes == {"sit_to_stand"}
