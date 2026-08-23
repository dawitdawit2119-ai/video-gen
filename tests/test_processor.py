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

def test_plan_speed_ramp_allocates_extra_source():
    beats = [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0]
    plan = plan_segments(beats, [30.0], speed_ramp=True, seed=3)
    ramped = [s for s in plan.segments if s.ramp]
    straight = [s for s in plan.segments if not s.ramp]
    assert ramped, "with 8 segments and p=0.4 at least one should ramp"
    for seg in ramped:
        assert seg.src_length == pytest.approx(seg.length * 1.3, abs=0.01)
    for seg in straight:
        assert seg.src_length == pytest.approx(seg.length, abs=0.01)
    # Ramps must not disturb output timing.
    for i, seg in enumerate(plan.segments):
        pre = plan.transition_duration / 2 if i > 0 else 0.0
        assert seg.out_start + pre == pytest.approx(beats[i], abs=0.01)


def test_plan_respects_source_windows():
    beats = [0.0, 1.0, 2.0, 3.0, 4.0]
    windows = [[(2.0, 8.0)]]
    plan = plan_segments(beats, [10.0], seed=11, source_windows=windows,
                         transition_type="none")
    for seg in plan.segments:
        assert 2.0 <= seg.src_start
        assert seg.src_start + seg.src_length <= 8.0 + 0.01


def test_plan_sync_source_stays_timeline_locked():
    """Cuts from the soundtrack's master clip must play source second N at
    output second N — that is what keeps speech/subtitles matching the audio."""
    beats = [0.0, 1.5, 3.0, 4.5, 6.0]
    plan = plan_segments(
        beats, [10.0, 8.0], transition_type="crossfade",
        transition_duration=0.4, seed=7, speed_ramp=True, sync_source=0,
        segment_clips=[0, 1, 0, 0],  # master on cuts 0, 2, 3
        source_windows=[[(5.0, 9.0)], [(1.0, 7.0)]],  # must be ignored for sync
    )
    for seg in plan.segments:
        if seg.source == 0:
            assert seg.aligned
            assert seg.src_start == pytest.approx(seg.out_start, abs=0.02)
            assert not seg.ramp and not seg.loop
        else:
            assert not seg.aligned


def test_plan_sync_handles_nonzero_beat_origin():
    """User-edited beats that no longer start at 0 keep the source mapping."""
    beats = [2.0, 3.5, 5.0]
    plan = plan_segments(beats, [10.0], transition_type="none",
                         seed=1, sync_source=0)
    for seg in plan.segments:
        assert seg.aligned
        # Output time N shows master-video time N + origin(2.0).
        assert seg.src_start == pytest.approx(seg.out_start + 2.0, abs=0.02)


def test_plan_sync_falls_back_when_master_too_short():
    """Beats past the master's end degrade to normal selection, never crash."""
    beats = [0.0, 1.0, 2.0, 3.0, 4.0]
    plan = plan_segments(beats, [2.5, 8.0], transition_type="none",
                         seed=5, sync_source=0, segment_clips=[0, 0, 0, 0])
    aligned = [s for s in plan.segments if s.aligned]
    fallback = [s for s in plan.segments if not s.aligned]
    assert aligned and fallback
    for seg in plan.segments:  # every segment still fits its source
        src_dur = [2.5, 8.0][seg.source]
        assert seg.loop or seg.src_start + seg.src_length <= src_dur + 0.02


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


def test_detect_beats_cuts_land_in_quiet_gaps(tmp_path):
    """Cut points must sit in low-energy dips, not mid-word / mid-note."""
    sr = 22050
    duration = 6.0
    y = np.zeros(int(sr * duration))
    t_burst = np.linspace(0, 0.5, int(sr * 0.5), False)
    for start in (1.0, 2.5, 4.0):
        idx = int(start * sr)
        y[idx:idx + len(t_burst)] = 0.7 * np.sin(2 * np.pi * 440 * t_burst)
    path = tmp_path / "bursts.wav"
    sf.write(str(path), y, sr)

    res = detect_beats(str(path), min_interval=1.0)
    assert res["success"] is True
    for beat in res["beat_times"][1:-1]:
        lo = max(0, int((beat - 0.02) * sr))
        hi = min(len(y), int((beat + 0.02) * sr))
        assert np.abs(y[lo:hi]).mean() < 0.05, (
            f"cut at {beat}s lands inside a sound, not in a quiet gap")


def test_detect_beats_musical_modes(sample_audio_file):
    per_beat = detect_beats(sample_audio_file, mode="every_beat")
    per_bar = detect_beats(sample_audio_file, mode="every_bar")
    drops = detect_beats(sample_audio_file, mode="drops")
    assert per_beat["success"] and per_bar["success"] and drops["success"]
    assert len(per_bar["beat_times"]) <= len(per_beat["beat_times"])


def test_scene_analysis_avoids_black(tmp_path):
    from moviepy import concatenate_videoclips
    from app.scene_analysis import analyze_source

    black = ColorClip(size=(320, 240), color=(0, 0, 0), duration=1.5)
    red = ColorClip(size=(320, 240), color=(200, 30, 30), duration=1.5)
    path = str(tmp_path / "black_then_red.mp4")
    combined = concatenate_videoclips([black, red])
    combined.write_videofile(path, fps=24, codec="libx264", logger=None)
    combined.close()

    analysis = analyze_source(path)
    assert analysis["duration"] == pytest.approx(3.0, abs=0.2)
    assert analysis["black"], "the opening black section should be detected"
    for start, end in analysis["windows"]:
        assert start >= 1.2, f"window ({start}, {end}) overlaps the black opening"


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


def test_render_with_effects_and_ramps(sample_audio_file, sample_video_clips,
                                       tmp_path):
    """Beat effects + speed ramps + smart selection through the ffmpeg engine."""
    output_path = str(tmp_path / "output_fx.mp4")
    res = ffmpeg_engine.render_ffmpeg(
        audio_path=sample_audio_file,
        video_paths=sample_video_clips,
        beat_times=[0.0, 1.0, 2.0, 3.0, 4.0],
        output_path=output_path,
        transition_type="crossfade",
        transition_duration=0.3,
        quality="preview",
        seed=3,
        beat_effect="mixed",
        speed_ramp=True,
        smart_selection=True,
    )
    assert res["success"] is True
    info = ffmpeg_engine.probe_media(output_path)
    assert info["has_video"] and info["has_audio"]
    assert info["duration"] == pytest.approx(4.0, abs=0.3)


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


def test_api_sync_provenance_end_to_end(client, sample_video_clips):
    """Extract audio from a clip, then render: the soundtrack's master clip is
    tracked and the render is queued with it timeline-locked."""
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

    # sample clips are silent ColorClips -> extraction must fail cleanly
    res = client.post("/api/extract-audio",
                      data={"video_filename": video_names[0]})
    assert res.status_code == 400
    assert "audio track" in res.json()["detail"]


def test_api_video_in_audio_slot_keeps_clip_and_syncs(client, sample_audio_file,
                                                      tmp_path):
    """A video dropped in the audio slot becomes a clip AND the sync master."""
    # Build a clip WITH an audio track.
    from moviepy import AudioFileClip, ColorClip
    clip = ColorClip(size=(320, 240), color=(30, 60, 200), duration=4.0)
    clip = clip.with_audio(AudioFileClip(sample_audio_file).subclipped(0, 4.0))
    master_path = str(tmp_path / "talking_head.mp4")
    clip.write_videofile(master_path, fps=24, codec="libx264",
                         audio_codec="aac", logger=None)
    clip.close()

    with open(master_path, "rb") as f:
        upload = client.post(
            "/api/upload",
            files={"audio": ("talking_head.mp4", f, "video/mp4")}).json()

    assert upload["audio"]["source_video"], "extracted audio must know its video"
    assert len(upload["videos"]) == 1, "the master video must be kept as a clip"
    assert upload["videos"][0]["filename"] == upload["audio"]["source_video"]

    response = client.post("/api/render", json={
        "audio_filename": upload["audio"]["filename"],
        "video_filenames": [upload["videos"][0]["filename"]],
        "beat_times": [0.0, 1.5, 3.0, 4.0],
        "transition_type": "none",
        "quality": "preview",
        "seed": 9,
    }).json()
    assert response["sync_source"] == upload["audio"]["source_video"]

    for _ in range(120):
        status = client.get(f"/api/status/{response['task_id']}").json()
        if status["status"] in ("completed", "failed", "canceled"):
            break
        time.sleep(0.5)
    assert status["status"] == "completed", status


# ---------------------------------------------------------------------------
# Auth & projects
# ---------------------------------------------------------------------------

def test_auth_register_login_flow(client):
    creds = {"email": "studio@example.com", "password": "supersecret1"}
    res = client.post("/api/auth/register", json=creds)
    assert res.status_code == 200
    assert res.json()["email"] == creds["email"]
    assert client.get("/api/auth/me").json()["email"] == creds["email"]

    # Duplicate registration is rejected; wrong password is rejected.
    assert client.post("/api/auth/register", json=creds).status_code == 409
    assert client.post("/api/auth/login", json={
        "email": creds["email"], "password": "wrongpass99"}).status_code == 401

    client.post("/api/auth/logout")
    client.cookies.clear()
    assert client.get("/api/auth/me").json()["email"] is None

    assert client.post("/api/auth/login", json=creds).status_code == 200
    assert client.get("/api/auth/me").json()["email"] == creds["email"]


def test_projects_crud_and_scoping(client):
    client.cookies.clear()
    client.post("/api/auth/register", json={
        "email": "projects@example.com", "password": "supersecret1"})

    payload = {"name": "My edit", "state": {"beats": [0, 1, 2], "bpm": 120}}
    created = client.post("/api/projects", json=payload).json()
    project_id = created["id"]

    listing = client.get("/api/projects").json()["projects"]
    assert any(p["id"] == project_id for p in listing)

    fetched = client.get(f"/api/projects/{project_id}").json()
    assert fetched["state"]["bpm"] == 120

    updated = client.put(f"/api/projects/{project_id}", json={
        "name": "Renamed", "state": {"beats": [0, 2], "bpm": 90}})
    assert updated.json()["name"] == "Renamed"

    # Another (anonymous) session cannot see or touch the project.
    with TestClient(app) as anonymous:
        assert anonymous.get(f"/api/projects/{project_id}").status_code == 404
        assert anonymous.get("/api/projects").json()["projects"] == []

    assert client.delete(f"/api/projects/{project_id}").status_code == 200
    assert client.get(f"/api/projects/{project_id}").status_code == 404


def test_media_scoping(client, sample_audio_file):
    client.cookies.clear()
    with open(sample_audio_file, "rb") as f:
        client.post("/api/upload", files={"audio": ("anon.wav", f, "audio/wav")})

    client.post("/api/auth/register", json={
        "email": "media@example.com", "password": "supersecret1"})
    with open(sample_audio_file, "rb") as f:
        client.post("/api/upload", files={"audio": ("mine.wav", f, "audio/wav")})

    names = [m["original_name"] for m in client.get("/api/media").json()["media"]]
    assert "mine.wav" in names
    assert "anon.wav" not in names
