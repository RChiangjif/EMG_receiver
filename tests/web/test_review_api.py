from __future__ import annotations

import csv
import asyncio
import json
from pathlib import Path
import subprocess
import time
from types import SimpleNamespace

import numpy as np
from fastapi.testclient import TestClient
from imageio_ffmpeg import get_ffmpeg_exe

from emg_receiver.app import RuntimeServices, create_app
from emg_receiver.review import ReviewService
from emg_receiver.runtime.event_bus import EventBus


class _Plugins:
    def statuses(self):
        return ()

    def set_mutations_locked(self, _locked):
        return None


class _Receiver:
    status = SimpleNamespace(as_dict=lambda: {"state": "connected"})


class _Waveform:
    sample_rate = 250
    acc_sample_rate = 50
    channel_indices = (0, 1, 2, 3)
    apply_filter = True
    filter_low_hz = 5.0
    filter_high_hz = 40.0

    def set_filter_range(self, low_hz, high_hz):
        self.filter_low_hz = float(low_hz)
        self.filter_high_hz = float(high_hz)

    def metadata(self):
        return {}


class _Sessions:
    def __init__(self, root: Path):
        self.sessions_root = root
        self.state = "idle"
        self.active = None


def _write_session(root: Path, key: str, state: str, started_ns: int, *, video=True):
    session = root / key
    (session / "camera").mkdir(parents=True)
    (session / "exg").mkdir()
    (session / "plugins" / "mediapipe_body_state").mkdir(parents=True)
    (session / "session.json").write_text(json.dumps({
        "session_id": key.replace("(walking)", ""),
        "state": state,
        "started_epoch_ns": started_ns,
        "stopped_epoch_ns": started_ns + 2_000_000_000,
        "settings": {"waveform_filter": {"low_hz": 5.0, "high_hz": 40.0}},
    }), encoding="utf-8")
    if video:
        (session / "camera" / "video.mp4").write_bytes(b"fake-mp4")
    with (session / "camera" / "frames.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(("frame_id", "capture_perf_ns", "timestamp_ns", "timestamp_iso"))
        writer.writerow((10, 1, started_ns, ""))
        writer.writerow((11, 2, started_ns + 100_000_000, ""))
    with (session / "exg" / "samples.csv").open("w", newline="", encoding="utf-8") as out:
        writer = csv.writer(out)
        writer.writerow(("timestamp_ns", "sensor_tick", "counter", "CH1", "CH2", "CH3", "CH4"))
        writer.writerow((started_ns, 1, 7, 1.0, 2.0, 3.0, 4.0))
    (session / "plugins" / "mediapipe_body_state" / "predictions.csv").write_text(
        "frame_id,timestamp_ns\n10,%d\n" % started_ns,
        encoding="utf-8",
    )
    return session


def _client(root: Path) -> TestClient:
    services = RuntimeServices(
        bus=EventBus(),
        receiver=_Receiver(),
        waveform=_Waveform(),
        plugins=_Plugins(),
        sessions=_Sessions(root),
        settings={},
        auto_plugins=(),
    )
    return TestClient(create_app(services))


def test_review_lists_only_finalized_video_sessions_newest_first_and_keeps_directory_key(tmp_path):
    _write_session(tmp_path, "older(walking)", "completed", 100)
    _write_session(tmp_path, "newer", "interrupted", 200)
    _write_session(tmp_path, "recording", "recording", 300)
    _write_session(tmp_path, "no-video", "completed", 400, video=False)
    (tmp_path / "broken").mkdir()

    with _client(tmp_path) as client:
        response = client.get("/api/v1/review/sessions")

    assert response.status_code == 200
    assert [item["session_key"] for item in response.json()] == ["newer", "older(walking)"]


def test_review_session_returns_timestamp_aligned_recorded_sources_and_video(tmp_path):
    start = 1_000_000_000
    session = _write_session(tmp_path, "demo(walking)", "completed", start)
    original_video = session / "camera" / "video.mp4"
    original_video.unlink()
    subprocess.run([
        get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
        "-i", "color=c=black:s=64x64:r=5:d=0.4", "-c:v", "mpeg4",
        str(original_video),
    ], check=True)
    original_bytes = original_video.read_bytes()
    assert b"mp4v" in original_bytes

    with _client(tmp_path) as client:
        payload = client.get("/api/v1/review/sessions/demo(walking)").json()
        video = client.get("/api/v1/review/sessions/demo(walking)/video")
        traversal = client.get("/api/v1/review/sessions/../video")

    assert payload["session_key"] == "demo(walking)"
    assert payload["display_filter"] == {"low_hz": 5.0, "high_hz": 40.0}
    assert [{key: row[key] for key in (
        "timestamp_ns", "counter", "CH1", "CH2", "CH3", "CH4",
    )} for row in payload["exg"]] == [{
        "timestamp_ns": start,
        "counter": 7,
        "CH1": 1.0,
        "CH2": 2.0,
        "CH3": 3.0,
        "CH4": 4.0,
    }]
    assert all(abs(payload["exg"][0][f"display_CH{channel}"]) < 1e-12 for channel in range(1, 5))
    assert payload["camera_frames"][1]["timestamp_ns"] == start + 100_000_000
    assert payload["body_timeline"][0]["state"] == "UNKNOWN"
    assert payload["rise_timestamps_ns"] == []
    assert video.status_code == 200
    assert b"avc1" in video.content
    assert original_video.read_bytes() == original_bytes
    assert traversal.status_code == 404

    playable = session / "camera" / "video_review_h264.mp4"
    assert playable.is_file()
    first_mtime = playable.stat().st_mtime_ns
    with _client(tmp_path) as client:
        second = client.get("/api/v1/review/sessions/demo(walking)/video")
    assert second.content == video.content
    assert playable.stat().st_mtime_ns == first_mtime


def test_review_rejects_parent_keys_and_external_session_or_file_symlinks(tmp_path):
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    external = tmp_path / "external"
    _write_session(tmp_path, "external", "completed", 10)
    (sessions / "linked").symlink_to(external, target_is_directory=True)
    internal = _write_session(sessions, "internal", "completed", 20)
    (internal / "camera" / "video.mp4").unlink()
    (internal / "camera" / "video.mp4").symlink_to(external / "camera" / "video.mp4")
    service = ReviewService(sessions)

    assert service.list_sessions() == []
    for key in ("..", ".", "../external"):
        try:
            service.video_path(key)
        except KeyError:
            pass
        else:
            raise AssertionError(f"unsafe key accepted: {key}")


def test_review_refilters_raw_with_current_display_settings_without_changing_session(tmp_path):
    session = _write_session(tmp_path, "demo", "completed", 1_000_000_000)
    samples_path = session / "exg/samples.csv"
    with samples_path.open("w", newline="", encoding="utf-8") as output:
        writer = csv.writer(output)
        writer.writerow(("timestamp_ns", "sensor_tick", "counter", "CH1", "CH2", "CH3", "CH4"))
        for index in range(1000):
            value = np.sin(2 * np.pi * 10 * index / 250) + np.sin(2 * np.pi * 60 * index / 250)
            writer.writerow((1_000_000_000 + index * 4_000_000, index, index % 250 + 1, *([value] * 4)))
    originals = {path: path.read_bytes() for path in (samples_path, session / "session.json")}

    with _client(tmp_path) as client:
        before = client.get("/api/v1/review/sessions/demo").json()
        response = client.patch("/api/v1/settings", json={
            "waveform_filter": {"low_hz": 20, "high_hz": 100},
        })
        assert response.status_code == 200
        after = client.get("/api/v1/review/sessions/demo").json()

    assert before["display_filter"] == {"low_hz": 5.0, "high_hz": 40.0}
    assert after["display_filter"] == {"low_hz": 20.0, "high_hz": 100.0}
    before_display = np.array([row["display_CH1"] for row in before["exg"]])
    after_display = np.array([row["display_CH1"] for row in after["exg"]])
    assert np.sqrt(np.mean((before_display - after_display) ** 2)) > 0.5
    assert [row["CH1"] for row in before["exg"]] == [row["CH1"] for row in after["exg"]]
    assert all(path.read_bytes() == content for path, content in originals.items())


def test_review_catalog_skips_malformed_manifests_without_hiding_valid_sessions(tmp_path):
    _write_session(tmp_path, "valid", "completed", 10)
    malformed = _write_session(tmp_path, "list-json", "completed", 20)
    (malformed / "session.json").write_text("[]", encoding="utf-8")
    bad_timestamp = _write_session(tmp_path, "bad-time", "completed", 30)
    manifest = json.loads((bad_timestamp / "session.json").read_text())
    manifest["started_epoch_ns"] = "not-an-integer"
    (bad_timestamp / "session.json").write_text(json.dumps(manifest), encoding="utf-8")

    assert [item["session_key"] for item in ReviewService(tmp_path).list_sessions()] == ["valid"]


def test_review_session_route_offloads_blocking_load_and_json_encoding(tmp_path, monkeypatch):
    _write_session(tmp_path, "slow", "completed", 10)
    original = ReviewService.load_session

    def slow_load(self, key, **filter_settings):
        time.sleep(0.12)
        payload = original(self, key, **filter_settings)
        payload["padding"] = ["x" * 1000] * 5000
        return payload

    monkeypatch.setattr(ReviewService, "load_session", slow_load)
    app = _client(tmp_path).app

    async def exercise():
        import httpx
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://testserver",
        ) as client:
            request = asyncio.create_task(client.get("/api/v1/review/sessions/slow"))
            started = time.perf_counter()
            await asyncio.sleep(0.02)
            tick_elapsed = time.perf_counter() - started
            response = await request
            return tick_elapsed, response

    elapsed, response = asyncio.run(exercise())
    assert elapsed < 0.08
    assert response.status_code == 200
