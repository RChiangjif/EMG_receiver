from __future__ import annotations

import asyncio
import json
import math
from pathlib import Path

import pytest

from emg_receiver.review import ReviewService
from emg_receiver import review_models
from emg_receiver.review_models import ReviewModelService
from emg_receiver.runtime.event_bus import EventBus


PROJECT = Path(__file__).resolve().parents[2]
ARTIFACTS = PROJECT / "demo_model" / "artifacts"
SESSIONS = PROJECT / "sessions"


def test_registry_catalog_lists_verified_window_architecture_models():
    service = ReviewModelService(EventBus(), ReviewService(SESSIONS), ARTIFACTS)

    models = service.list_models()

    assert len(models) == 3 * len(list((ARTIFACTS / "runs").glob("*/manifest.json")))
    assert {item["architecture"] for item in models} == {"logistic", "mlp", "cnn"}
    assert {item["window_samples"] for item in models} == {125, 250}
    assert all(item["model_id"] == f'{item["run_id"]}--{item["architecture"]}' for item in models)
    assert all(item["verified"] is True for item in models)
    assert all(service._models[item["model_id"]]["path"] == ARTIFACTS / "runs" / item["run_id"] / "models" / item["architecture"] / "model.npz" for item in models)
    assert all(math.isfinite(item["oof_log_loss"]) and item["oof_log_loss"] >= 0 for item in models)
    for item in models:
        report = json.loads((ARTIFACTS / "runs" / item["run_id"] / "metrics.json").read_text())
        assert item["oof_event_f1"] == pytest.approx(
            report["architectures"][item["architecture"]]["event_f1"]
        )


def test_oof_log_loss_uses_each_models_held_out_truth(tmp_path):
    path = tmp_path / "oof_predictions.csv"
    path.write_text(
        "architecture,session_id,timestamp_ns,rising_probability,threshold,actual_label\n"
        "logistic,s1,1,0.8,0.5,1\n"
        "logistic,s2,2,0.2,0.5,0\n"
        "cnn,s1,1,0.25,0.5,1\n"
        "cnn,s2,2,0.75,0.5,0\n",
        encoding="utf-8",
    )

    losses = review_models.oof_log_losses(path)

    assert losses["logistic"] == pytest.approx(-math.log(0.8))
    assert losses["cnn"] == pytest.approx(-math.log(0.25))


@pytest.mark.asyncio
async def test_enabling_models_is_idempotent_and_shares_one_live_subscription():
    bus = EventBus()
    service = ReviewModelService(bus, ReviewService(SESSIONS), ARTIFACTS)
    first, second = [item["model_id"] for item in service.list_models()[:2]]

    await service.set_enabled(first, True)
    await service.set_enabled(first, True)
    await service.set_enabled(second, True)
    assert len(bus._subscriptions["waveform.exg"]) == 1
    assert len(service.enabled_model_ids) == 2

    await service.set_enabled(first, False)
    assert bus.has_subscribers("waveform.exg")
    await service.set_enabled(second, False)
    await asyncio.sleep(0)
    assert not bus.has_subscribers("waveform.exg")


@pytest.mark.asyncio
async def test_offline_replay_is_cached_per_session_and_model():
    calls = []

    def replay(model_path, session_path):
        calls.append((model_path, session_path))
        return {"probabilities": [], "trigger_timestamps_ns": []}

    service = ReviewModelService(
        EventBus(), ReviewService(SESSIONS), ARTIFACTS, replay_fn=replay,
    )
    model_id = service.list_models()[0]["model_id"]
    session_key = ReviewService(SESSIONS).list_sessions()[0]["session_key"]

    first = await service.replay(session_key, model_id)
    second = await service.replay(session_key, model_id)

    assert first is second
    assert len(calls) == 1


def test_model_modules_are_not_plugin_or_recording_participants():
    service = ReviewModelService(EventBus(), ReviewService(SESSIONS), ARTIFACTS)

    assert not hasattr(service, "on_session_start")
    assert not hasattr(service, "on_session_stop")
