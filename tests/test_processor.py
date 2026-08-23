import os

# Configure SQLite memory DB for testing prior to app import
os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import pytest
import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient
from moviepy import ColorClip

from app.database import init_db
from app.main import app
from app.video_processor import detect_beats, render_beat_synced_video, extract_audio_from_video

client = TestClient(app)


@pytest.fixture(autouse=True)
def setup_test_db():
    init_db()
    yield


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
        audio_data[idx:idx+1000] += 0.8
        
    sf.write(str(audio_path), audio_data, sr)
    return str(audio_path)


@pytest.fixture
def sample_video_clips(tmp_path):
    """Generate two sample 3-second colored video clips."""
    v1_path = str(tmp_path / "clip1.mp4")
    v2_path = str(tmp_path / "clip2.mp4")

    c1 = ColorClip(size=(320, 240), color=(255, 0, 0), duration=3.0)
    c2 = ColorClip(size=(320, 240), color=(0, 255, 0), duration=3.0)

    c1.write_videofile(v1_path, fps=24, codec="libx264", logger=None)
    c2.write_videofile(v2_path, fps=24, codec="libx264", logger=None)

    c1.close()
    c2.close()

    return [v1_path, v2_path]


def test_detect_beats(sample_audio_file):
    """Test beat detection function on synthetic audio."""
    res = detect_beats(sample_audio_file, min_interval=1.0)
    assert res["success"] is True
    assert "beat_times" in res
    assert len(res["beat_times"]) >= 2
    assert res["duration"] > 0.0


def test_render_beat_synced_video(sample_audio_file, sample_video_clips, tmp_path):
    """Test end-to-end beat-synced video rendering engine."""
    output_path = str(tmp_path / "output_test.mp4")
    beat_times = [0.0, 1.5, 3.0, 4.5]

    progress_records = []
    def progress_cb(pct, msg):
        progress_records.append((pct, msg))

    res = render_beat_synced_video(
        audio_path=sample_audio_file,
        video_paths=sample_video_clips,
        beat_times=beat_times,
        output_path=output_path,
        transition_type="crossfade",
        transition_duration=0.3,
        randomize_clips=False,
        progress_callback=progress_cb
    )

    assert res["success"] is True
    assert os.path.exists(output_path)
    assert os.path.getsize(output_path) > 0
    assert len(progress_records) > 0


def test_api_upload_and_status(sample_audio_file):
    """Test file upload endpoint."""
    with open(sample_audio_file, "rb") as f:
        response = client.post(
            "/api/upload",
            files={"audio": ("test_synth.wav", f, "audio/wav")}
        )
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "success"
    assert data["audio"]["original_name"] == "test_synth.wav"
