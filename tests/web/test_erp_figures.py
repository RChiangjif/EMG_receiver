import csv
import threading

import numpy as np

from emg_receiver.erp_figures import ErpFigureWorker, write_rms_figures
from tests.web.test_preprocessing_api import EPOCH_NS, SECOND_NS, _sit_observations, write_rises, write_samples
from tests.web.test_review_api import _client, _write_session


def test_worker_draws_in_order_and_redraws_a_session_asked_for_while_drawing(tmp_path):
    first_started, release = threading.Event(), threading.Event()
    calls = []

    def generate(root, key):
        calls.append((root, key))
        if len(calls) == 1:
            first_started.set()
            assert release.wait(5)
        if key == "broken":
            raise RuntimeError("drawing failed")

    worker = ErpFigureWorker(tmp_path, generate)
    worker.schedule("a")
    assert first_started.wait(5)
    for key in ("broken", "a", "broken", "b"):
        worker.schedule(key)
    release.set()
    assert worker.wait(5)
    assert calls == [(tmp_path, "a"), (tmp_path, "broken"), (tmp_path, "a"), (tmp_path, "b")]
    worker.schedule("c")
    assert worker.wait(5)
    assert calls[-1] == (tmp_path, "c")


def test_sessions_without_labels_or_samples_are_skipped(tmp_path):
    session = _write_session(tmp_path, "no_camera", "completed", EPOCH_NS)
    write_samples(session, np.arange(10) * 4_000_000, np.zeros((4, 10)))
    assert write_rms_figures(tmp_path, "no_camera") == {}
    assert write_rms_figures(tmp_path, "missing") == {}
    assert not (session / "analysis").exists()


def test_deleting_epochs_redraws_the_rms_erp_and_drops_an_emptied_event(tmp_path, monkeypatch):
    session = _write_session(tmp_path, "demo", "completed", EPOCH_NS)
    offsets = np.arange(2_501) * 4_000_000
    write_samples(session, offsets, np.random.default_rng(11).normal(scale=1e-4, size=(4, len(offsets))))
    write_rises(session, [3 * SECOND_NS])
    monkeypatch.setattr("emg_receiver.preprocessing_view.read_pose_observations", lambda *_: _sit_observations())
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "mpl"))
    output = session / "analysis"
    with _client(tmp_path) as client:
        figures = client.app.state.erp_figures
        first_sit = client.delete(
            f"/api/v1/preprocessing/sessions/demo/labels/1?timestamp_ns={EPOCH_NS + 1_500_000_000}&event=sit",
        )
        assert first_sit.status_code == 200
        assert figures.wait(30)
        assert sorted(path.name for path in output.iterdir()) == [
            "erp_rms_rise.csv", "erp_rms_rise.png", "erp_rms_rise_vs_sit.png", "erp_rms_sit.csv", "erp_rms_sit.png",
        ]
        with (output / "erp_rms_sit.csv").open(newline="", encoding="utf-8") as source:
            assert {row["CH1_sem_mV"] for row in csv.DictReader(source)} == {"0"}  # one sit epoch left
        last_sit = client.delete(
            f"/api/v1/preprocessing/sessions/demo/labels/1?timestamp_ns={EPOCH_NS + 5_400_000_000}&event=sit",
        )
        assert last_sit.status_code == 200
        assert figures.wait(30)
        assert sorted(path.name for path in output.iterdir()) == ["erp_rms_rise.csv", "erp_rms_rise.png"]
