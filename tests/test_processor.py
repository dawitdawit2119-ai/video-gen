import os

# Test configuration must be set before app modules are imported.
os.environ["DATABASE_URL"] = "sqlite:///:memory:"
os.environ["RENDER_EXECUTOR"] = "sync"

import time

import numpy as np
import pytest
import soundfile as sf
from fastapi.testclient import TestClient
from moviepy import ColorClip

from app import ffmpeg_engine
from app.analysis import detect_beats
from app.database import init_db
from app.main import app
from app.planning import plan_segments
from app.video_processor import render_beat_synced_video


@pytest.fixture(autouse=True)
def setup_test_db():
    init_db()
    yield


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def sample_audio_file(tmp_path):
    """Generate a sample 5-second sine wave audio file with pulse beats."""
    audio_path = tmp_path / "test_synth.wav"
    sr = 22050
    duration = 5.0
    t = np.linspace(0, duration, int(sr * duration), False)

    audio_data = 0.3 * np.sin(2 * np.pi * 440 * t)
    for i in range(1, 5):
        idx = int(i * sr)
        audio_data[idx:idx + 1000] += 0.8

    sf.write(str(audio_path), audio_data, sr)
    return str(audio_path)


@pytest.fixture
def sample_video_clips(tmp_path):
    """Generate two sample 3-second colored video clips."""
    paths = []
    for name, color in [("clip1.mp4", (255, 0, 0)), ("clip2.mp4", (0, 255, 0))]:
        path = str(tmp_path / name)
        clip = ColorClip(size=(320, 240), color=color, duration=3.0)
        clip.write_videofile(path, fps=24, codec="libx264", logger=None)
        clip.close()
        paths.append(path)
    return paths


# ---------------------------------------------------------------------------
# Segment planning (timing correctness)
# ---------------------------------------------------------------------------

def test_plan_keeps_cuts_on_beats():
    """Transition padding must never shift cut points off the beat grid."""
    beats = [0.0, 1.5, 3.0, 4.5, 6.0]
    plan = plan_segments(beats, [10.0, 8.0], transition_type="crossfade",
                         transition_duration=0.4, seed=7)
    td = plan.transition_duration
    assert td > 0
    for i, seg in enumerate(plan.segments):
        pre = td / 2 if i > 0 else 0.0
        # Each segment's visible start (out_start + pre-padding) is its beat.
        assert seg.out_start + pre == pytest.approx(beats[i], abs=0.01)
    assert plan.total_duration == pytest.approx(6.0)


def test_plan_is_deterministic_with_seed():
    beats = [0.0, 1.0, 2.0, 3.0]
    a = plan_segments(beats, [5.0, 5.0, 5.0], seed=42)
    b = plan_segments(beats, [5.0, 5.0, 5.0], seed=42)
    assert [(s.source, s.src_start, s.transition) for s in a.segments] == \
           [(s.source, s.src_start, s.transition) for s in b.segments]


def test_plan_respects_segment_clip_assignments():
    beats = [0.0, 1.0, 2.0, 3.0]
    plan = plan_segments(beats, [5.0, 5.0], seed=1,
                         segment_clips=[1, None, 0])
    assert plan.segments[0].source == 1
    assert plan.segments[2].source == 0


def test_plan_clamps_transition_to_short_segments():
    plan = plan_segments([0.0, 0.4, 0.8], [5.0], transition_duration=1.0)
    assert plan.transition_duration <= 0.45 * 0.4 + 1e-6


# ---------------------------------------------------------------------------
# Beat detection
# ---------------------------------------------------------------------------

def test_detect_beats(sample_audio_file):
    res = detect_beats(sample_audio_file, min_interval=1.0)
    assert res["success"] is True
    assert len(res["beat_times"]) >= 2
    assert res["duration"] > 0.0
    assert res["candidates"], "onset candidates should be returned for the editor"
    assert all(0.0 <= s <= 1.0 for _, s in res["candidates"])


def test_detect_beats_max_cuts(sample_audio_file):
    res = detect_beats(sample_audio_file, min_interval=0.5, max_cuts=3)
    assert len(res["beat_times"]) <= 4  # endpoints + capped interior markers


# ---------------------------------------------------------------------------
# Render engines
# ---------------------------------------------------------------------------

def test_render_ffmpeg_engine(sample_audio_file, sample_video_clips, tmp_path):
    output_path = str(tmp_path / "output_ffmpeg.mp4")
    progress = []
    res = ffmpeg_engine.render_ffmpeg(
        audio_path=sample_audio_file,
        video_paths=sample_video_clips,
        beat_times=[0.0, 1.5, 3.0, 4.5],
        output_path=output_path,
        transition_type="mixed",
        transition_duration=0.3,
        quality="preview",
        seed=99,
        progress_callback=lambda p, m: progress.append(p),
    )
    assert res["success"] is True
    assert os.path.getsize(output_path) > 0
    assert progress
    info = ffmpeg_engine.probe_media(output_path)
    assert info["has_video"] and info["has_audio"]
    assert info["duration"] == pytest.approx(4.5, abs=0.3)


def test_render_moviepy_fallback(sample_audio_file, sample_video_clips, tmp_path,
                                 monkeypatch):
    monkeypatch.setenv("RENDER_ENGINE", "moviepy")
    output_path = str(tmp_path / "output_moviepy.mp4")
    res = render_beat_synced_video(
        audio_path=sample_audio_file,
        video_paths=sample_video_clips,
        beat_times=[0.0, 1.5, 3.0, 4.5],
        output_path=output_path,
        transition_type="crossfade",
        transition_duration=0.3,
        quality="preview",
        randomize_clips=False,
        seed=5,
    )
    assert res["success"] is True
    assert res["engine"] == "moviepy"
    assert os.path.getsize(output_path) > 0


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------

def test_api_upload_audio(client, sample_audio_file):
    with open(sample_audio_file, "rb") as f:
        response = client.post(
            "/api/upload",
            files={"audio": ("test_synth.wav", f, "audio/wav")},
        )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["audio"]["original_name"] == "test_synth.wav"


def test_api_rejects_path_traversal(client):
    response = client.post("/api/extract-audio",
                           data={"video_filename": "..\\..\\secrets.mp4"})
    assert response.status_code == 400

    response = client.post("/api/analyze-audio",
                           data={"audio_filename": "../../../etc/passwd"})
    assert response.status_code == 400

    response = client.post("/api/render", json={
        "audio_filename": "../evil.mp3",
        "video_filenames": ["vid_ok.mp4"],
        "beat_times": [0.0, 1.0],
    })
    assert response.status_code == 422


def test_api_rejects_bad_render_params(client):
    response = client.post("/api/render", json={
        "audio_filename": "audio_ok.mp3",
        "video_filenames": ["vid_ok.mp4"],
        "beat_times": [0.0, 1.0],
        "quality": "8k-imax",
    })
    assert response.status_code == 422


def test_api_render_end_to_end(client, sample_audio_file, sample_video_clips):
    """Upload -> analyze -> render -> status through the real API."""
    with open(sample_audio_file, "rb") as f:
        upload = client.post(
            "/api/upload", files={"audio": ("song.wav", f, "audio/wav")}).json()
    audio_name = upload["audio"]["filename"]

    video_files = [open(p, "rb") for p in sample_video_clips]
    try:
        upload = client.post("/api/upload", files=[
            ("videos", (os.path.basename(p), fh, "video/mp4"))
            for p, fh in zip(sample_video_clips, video_files)
        ]).json()
    finally:
        for fh in video_files:
            fh.close()
    video_names = [v["filename"] for v in upload["videos"]]

    analysis = client.post("/api/analyze-audio",
                           data={"audio_filename": audio_name,
                                 "min_interval": 1.0}).json()
    assert len(analysis["beat_times"]) >= 2

    response = client.post("/api/render", json={
        "audio_filename": audio_name,
        "video_filenames": video_names,
        "beat_times": analysis["beat_times"],
        "transition_type": "crossfade",
        "quality": "preview",
        "seed": 123,
    })
    assert response.status_code == 200
    task_id = response.json()["task_id"]
    assert response.json()["seed"] == 123

    # Sync executor still runs in a worker thread; wait for completion.
    status = None
    for _ in range(120):
        status = client.get(f"/api/status/{task_id}").json()
        if status["status"] in ("completed", "failed", "canceled"):
            break
        time.sleep(0.5)
    assert status["status"] == "completed", status
    assert status["seed"] == 123

    filename = status["result"]["filename"]
    download = client.get(f"/api/download/{filename}")
    assert download.status_code == 200
    assert len(download.content) > 0

    renders = client.get("/api/renders").json()["renders"]
    assert any(r["task_id"] == task_id for r in renders)
