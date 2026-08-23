import asyncio
import json
import os
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

from fastapi import (Depends, FastAPI, File, Form, HTTPException, Request,
                     UploadFile)
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from app.analysis import detect_beats
from app.database import (MediaFileRecord, RenderTaskRecord, get_db, init_db)
from app.ffmpeg_engine import probe_media
from app.jobs import (TERMINAL_STATES, RenderJobManager, reap_stale_tasks)
from app.paths import EXPORT_DIR, STATIC_DIR, UPLOAD_DIR
from app.planning import ASPECT_RATIOS, COLOR_FILTERS, QUALITY_PRESETS
from app.storage import (BUCKET_AUDIO, BUCKET_EXPORTS, BUCKET_VIDEOS,
                         download_file_from_minio, init_minio, presigned_url,
                         try_upload_to_minio)
from app.video_processor import extract_audio_from_video

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "500"))
RETENTION_HOURS = float(os.getenv("RETENTION_HOURS", "24"))
CLEANUP_INTERVAL_MIN = float(os.getenv("CLEANUP_INTERVAL_MIN", "30"))

AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".webm", ".mkv", ".m4v"}

_SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$")


def _check_name(filename: str) -> str:
    """Reject path traversal and unexpected characters in client-sent names."""
    name = Path(filename).name
    if name != filename or not _SAFE_NAME_RE.match(name) or ".." in name:
        raise ValueError("Invalid filename.")
    return name


def _safe_name(filename: str) -> str:
    """_check_name for path/form parameters: invalid names become HTTP 400."""
    try:
        return _check_name(filename)
    except ValueError:
        raise HTTPException(status_code=400, detail="Invalid filename.")


def _cache_sweeper(stop_event: threading.Event):
    """Periodically delete local cache files older than the retention window.

    Uploads and exports are mirrored to MinIO on write; local copies are only
    a cache and are re-fetched on demand.
    """
    interval = CLEANUP_INTERVAL_MIN * 60
    while not stop_event.wait(interval):
        cutoff = time.time() - RETENTION_HOURS * 3600
        for directory in (UPLOAD_DIR, EXPORT_DIR):
            try:
                for entry in directory.iterdir():
                    if entry.name == ".gitkeep" or not entry.is_file():
                        continue
                    if entry.stat().st_mtime < cutoff:
                        entry.unlink(missing_ok=True)
            except OSError as err:
                print(f"Cache cleanup warning: {err}")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    init_minio()
    reaped = reap_stale_tasks()
    if reaped:
        print(f"Reaped {reaped} render task(s) interrupted by restart.")
    app.state.job_manager = RenderJobManager()
    stop_event = threading.Event()
    sweeper = threading.Thread(target=_cache_sweeper, args=(stop_event,), daemon=True)
    sweeper.start()
    yield
    stop_event.set()
    app.state.job_manager.shutdown()


app = FastAPI(title="BeatSync Video Generator API", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Uploads
# ---------------------------------------------------------------------------

def _save_upload(upload: UploadFile, dest: Path) -> int:
    """Stream an upload to disk with a size cap. Returns bytes written."""
    limit = MAX_UPLOAD_MB * 1024 * 1024
    written = 0
    try:
        with open(dest, "wb") as out:
            while chunk := upload.file.read(1024 * 1024):
                written += len(chunk)
                if written > limit:
                    raise HTTPException(
                        status_code=413,
                        detail=f"File exceeds the {MAX_UPLOAD_MB} MB upload limit.")
                out.write(chunk)
    except HTTPException:
        dest.unlink(missing_ok=True)
        raise
    return written


def _register_media(db: Session, original: str, stored: str, file_type: str,
                    bucket: Optional[str], minio_obj: Optional[str],
                    duration: Optional[float], size_bytes: Optional[int]) -> None:
    db.add(MediaFileRecord(
        id=uuid.uuid4().hex,
        original_filename=original,
        stored_filename=stored,
        file_type=file_type,
        duration=duration,
        size_bytes=size_bytes,
        minio_bucket=bucket if minio_obj else None,
        minio_object_name=minio_obj,
    ))
    db.commit()


def _ingest_audio(db: Session, audio: UploadFile) -> dict:
    ext = Path(audio.filename or "").suffix.lower() or ".mp3"
    if ext not in AUDIO_EXTS | VIDEO_EXTS:
        raise HTTPException(status_code=400,
                            detail=f"Unsupported audio format: {ext}")

    if ext in VIDEO_EXTS:
        # A video was dropped in the audio slot: extract its soundtrack.
        temp_path = UPLOAD_DIR / f"temp_vid_{uuid.uuid4().hex[:8]}{ext}"
        _save_upload(audio, temp_path)
        audio_name = f"audio_ext_{uuid.uuid4().hex[:8]}.mp3"
        local_path = UPLOAD_DIR / audio_name
        try:
            result = extract_audio_from_video(str(temp_path), str(local_path))
        finally:
            temp_path.unlink(missing_ok=True)
        original_name = f"Extracted Audio ({audio.filename})"
        duration = result["duration"]
    else:
        audio_name = f"audio_{uuid.uuid4().hex[:8]}{ext}"
        local_path = UPLOAD_DIR / audio_name
        _save_upload(audio, local_path)
        original_name = audio.filename
        try:
            duration = round(probe_media(str(local_path))["duration"], 2)
        except Exception:
            duration = None

    minio_obj = try_upload_to_minio(BUCKET_AUDIO, audio_name, str(local_path),
                                    "audio/mpeg")
    _register_media(db, original_name, audio_name, "audio", BUCKET_AUDIO,
                    minio_obj, duration, local_path.stat().st_size)
    return {"filename": audio_name, "original_name": original_name,
            "duration": duration}


def _ingest_video(db: Session, video: UploadFile) -> dict:
    ext = Path(video.filename or "").suffix.lower() or ".mp4"
    if ext not in VIDEO_EXTS:
        raise HTTPException(status_code=400,
                            detail=f"Unsupported video format: {ext}")
    video_name = f"vid_{uuid.uuid4().hex[:8]}{ext}"
    local_path = UPLOAD_DIR / video_name
    _save_upload(video, local_path)
    try:
        duration = round(probe_media(str(local_path))["duration"], 2)
    except Exception:
        duration = None
    minio_obj = try_upload_to_minio(BUCKET_VIDEOS, video_name, str(local_path),
                                    "video/mp4")
    _register_media(db, video.filename, video_name, "video", BUCKET_VIDEOS,
                    minio_obj, duration, local_path.stat().st_size)
    return {"filename": video_name, "original_name": video.filename,
            "duration": duration}


@app.post("/api/upload")
def upload_files(
    audio: Optional[UploadFile] = File(None),
    videos: List[UploadFile] = File([]),
    db: Session = Depends(get_db),
):
    """Upload audio and/or video files. Sync endpoint: runs in the threadpool."""
    saved_audio = _ingest_audio(db, audio) if audio and audio.filename else None
    saved_videos = [_ingest_video(db, v) for v in videos if v.filename]
    return {"status": "success", "audio": saved_audio, "videos": saved_videos}


@app.post("/api/extract-audio")
def extract_audio_from_clip(video_filename: str = Form(...),
                            db: Session = Depends(get_db)):
    """Extract the audio track from an already-uploaded video clip."""
    video_filename = _safe_name(video_filename)
    local_video_path = UPLOAD_DIR / video_filename
    if not local_video_path.exists():
        try:
            download_file_from_minio(BUCKET_VIDEOS, video_filename,
                                     str(local_video_path))
        except Exception:
            raise HTTPException(status_code=404, detail="Video clip not found.")

    audio_name = f"audio_ext_{uuid.uuid4().hex[:8]}.mp3"
    local_audio_path = UPLOAD_DIR / audio_name
    try:
        result = extract_audio_from_video(str(local_video_path), str(local_audio_path))
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))

    minio_obj = try_upload_to_minio(BUCKET_AUDIO, audio_name,
                                    str(local_audio_path), "audio/mpeg")
    original_name = f"Audio from {video_filename}"
    _register_media(db, original_name, audio_name, "audio", BUCKET_AUDIO,
                    minio_obj, result["duration"], local_audio_path.stat().st_size)
    return {
        "status": "success",
        "audio": {"filename": audio_name, "original_name": original_name,
                  "duration": result["duration"]},
    }


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------

@app.post("/api/analyze-audio")
def analyze_audio(
    audio_filename: str = Form(...),
    min_interval: float = Form(1.0, ge=0.1, le=10.0),
    max_cuts: Optional[int] = Form(None, ge=2, le=500),
):
    """Detect beats/onsets. Sync endpoint: librosa runs in the threadpool."""
    audio_filename = _safe_name(audio_filename)
    audio_path = UPLOAD_DIR / audio_filename
    if not audio_path.exists():
        try:
            download_file_from_minio(BUCKET_AUDIO, audio_filename, str(audio_path))
        except Exception:
            raise HTTPException(status_code=404, detail="Audio file not found.")
    return detect_beats(str(audio_path), min_interval=min_interval,
                        max_cuts=max_cuts)


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------

class RenderRequest(BaseModel):
    audio_filename: str
    video_filenames: List[str] = Field(min_length=1, max_length=50)
    beat_times: List[float] = Field(min_length=2, max_length=2000)
    transition_type: str = "mixed"
    transition_duration: float = Field(0.5, ge=0.0, le=1.5)
    aspect_ratio: str = "16:9"
    color_filter: str = "none"
    quality: str = "standard"
    randomize_clips: bool = True
    seed: Optional[int] = Field(None, ge=0, lt=2**31)
    segment_clips: Optional[List[Optional[int]]] = None

    @field_validator("audio_filename")
    @classmethod
    def _check_audio_name(cls, v):
        return _check_name(v)

    @field_validator("video_filenames")
    @classmethod
    def _check_video_names(cls, v):
        return [_check_name(name) for name in v]

    @field_validator("aspect_ratio")
    @classmethod
    def _check_aspect(cls, v):
        if v not in ASPECT_RATIOS:
            raise ValueError(f"aspect_ratio must be one of {sorted(ASPECT_RATIOS)}")
        return v

    @field_validator("color_filter")
    @classmethod
    def _check_filter(cls, v):
        if v not in COLOR_FILTERS:
            raise ValueError(f"color_filter must be one of {sorted(COLOR_FILTERS)}")
        return v

    @field_validator("quality")
    @classmethod
    def _check_quality(cls, v):
        if v not in QUALITY_PRESETS:
            raise ValueError(f"quality must be one of {sorted(QUALITY_PRESETS)}")
        return v


@app.post("/api/render")
def start_render(req: RenderRequest, request: Request,
                 db: Session = Depends(get_db)):
    """Queue a background render job."""
    task_id = uuid.uuid4().hex
    seed = req.seed if req.seed is not None else uuid.uuid4().int % (2**31)

    db.add(RenderTaskRecord(
        task_id=task_id,
        status="queued",
        progress=0.0,
        status_message="Waiting for a render worker...",
        kind="preview" if req.quality == "preview" else "final",
        audio_filename=req.audio_filename,
        video_filenames=req.video_filenames,
        beat_times=req.beat_times,
        segment_clips=req.segment_clips,
        transition_type=req.transition_type,
        transition_duration=req.transition_duration,
        aspect_ratio=req.aspect_ratio,
        color_filter=req.color_filter,
        quality=req.quality,
        seed=seed,
    ))
    db.commit()

    payload = req.model_dump()
    payload["seed"] = seed
    request.app.state.job_manager.submit(task_id, payload)
    return {"status": "queued", "task_id": task_id, "seed": seed}


def _task_status_dict(task: RenderTaskRecord) -> dict:
    return {
        "task_id": task.task_id,
        "status": task.status,
        "progress": task.progress,
        "status_message": task.status_message,
        "kind": task.kind,
        "quality": task.quality,
        "seed": task.seed,
        "created_at": task.created_at.isoformat() if task.created_at else None,
        "result": {
            "filename": task.output_filename,
            "minio_bucket": task.minio_bucket,
            "minio_object": task.minio_object_name,
        } if task.status == "completed" else None,
        "error": task.error,
    }


def _fetch_status(task_id: str) -> Optional[dict]:
    from app.database import SessionLocal
    db = SessionLocal()
    try:
        task = db.query(RenderTaskRecord).filter(
            RenderTaskRecord.task_id == task_id).first()
        return _task_status_dict(task) if task else None
    finally:
        db.close()


@app.get("/api/status/{task_id}")
def get_task_status(task_id: str):
    status = _fetch_status(task_id)
    if status is None:
        raise HTTPException(status_code=404, detail="Task ID not found.")
    return status


@app.get("/api/status/{task_id}/stream")
async def stream_task_status(task_id: str):
    """Server-Sent Events stream of task progress until a terminal state."""
    if await run_in_threadpool(_fetch_status, task_id) is None:
        raise HTTPException(status_code=404, detail="Task ID not found.")

    async def event_stream():
        while True:
            status = await run_in_threadpool(_fetch_status, task_id)
            if status is None:
                break
            yield f"data: {json.dumps(status)}\n\n"
            if status["status"] in TERMINAL_STATES:
                break
            await asyncio.sleep(0.7)

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/tasks/{task_id}/cancel")
def cancel_task(task_id: str, request: Request):
    if request.app.state.job_manager.cancel(task_id):
        return {"status": "canceled", "task_id": task_id}
    raise HTTPException(status_code=409,
                        detail="Task is not running (already finished or unknown).")


# ---------------------------------------------------------------------------
# History & media access
# ---------------------------------------------------------------------------

@app.get("/api/renders")
def list_renders(limit: int = 20, db: Session = Depends(get_db)):
    """Recent render tasks, newest first."""
    tasks = (db.query(RenderTaskRecord)
             .order_by(RenderTaskRecord.created_at.desc())
             .limit(min(max(limit, 1), 100)).all())
    return {"renders": [_task_status_dict(t) for t in tasks]}


@app.get("/api/media")
def list_media(file_type: Optional[str] = None, limit: int = 50,
               db: Session = Depends(get_db)):
    query = db.query(MediaFileRecord)
    if file_type in ("audio", "video"):
        query = query.filter(MediaFileRecord.file_type == file_type)
    records = (query.order_by(MediaFileRecord.created_at.desc())
               .limit(min(max(limit, 1), 200)).all())
    return {"media": [{
        "filename": r.stored_filename,
        "original_name": r.original_filename,
        "file_type": r.file_type,
        "duration": r.duration,
        "size_bytes": r.size_bytes,
        "created_at": r.created_at.isoformat() if r.created_at else None,
    } for r in records]}


@app.get("/api/media-url/{filename}")
def get_media_url(filename: str):
    """Preferred playback URL for an export: presigned MinIO, or local fallback."""
    filename = _safe_name(filename)
    url = presigned_url(BUCKET_EXPORTS, filename)
    return {"url": url or f"/api/preview/{filename}", "presigned": url is not None}


def _resolve_export(filename: str) -> Path:
    file_path = EXPORT_DIR / filename
    if not file_path.exists():
        try:
            download_file_from_minio(BUCKET_EXPORTS, filename, str(file_path))
        except Exception:
            raise HTTPException(status_code=404, detail="Video file not found.")
    return file_path


@app.get("/api/download/{filename}")
def download_video(filename: str):
    filename = _safe_name(filename)
    return FileResponse(path=_resolve_export(filename), filename=filename,
                        media_type="video/mp4")


@app.get("/api/preview/{filename}")
def preview_video(filename: str):
    filename = _safe_name(filename)
    return FileResponse(path=_resolve_export(filename), media_type="video/mp4")


# Local upload cache (audio preview in the browser) and the SPA itself.
app.mount("/uploads", StaticFiles(directory=str(UPLOAD_DIR)), name="uploads")
app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
