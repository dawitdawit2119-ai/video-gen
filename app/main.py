import os
import uuid
import shutil
import threading
from pathlib import Path
from datetime import datetime
from typing import List, Dict, Any, Optional

from fastapi import FastAPI, File, UploadFile, Form, HTTPException, Depends
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.video_processor import detect_beats, render_beat_synced_video, extract_audio_from_video
from app.database import init_db, SessionLocal, MediaFileRecord, RenderTaskRecord
from app.storage import (
    init_minio,
    upload_file_to_minio,
    download_file_from_minio,
    get_minio_object_stream,
    BUCKET_AUDIO,
    BUCKET_VIDEOS,
    BUCKET_EXPORTS
)

BASE_DIR = Path(__file__).resolve().parent.parent
UPLOAD_DIR = BASE_DIR / "uploads"
EXPORT_DIR = BASE_DIR / "exports"
STATIC_DIR = BASE_DIR / "app" / "static"

UPLOAD_DIR.mkdir(exist_ok=True)
EXPORT_DIR.mkdir(exist_ok=True)

app = FastAPI(title="BeatSync Video Generator API")


@app.on_event("startup")
def on_startup():
    init_db()
    init_minio()


class RenderRequest(BaseModel):
    audio_filename: str
    video_filenames: List[str]
    beat_times: List[float]
    transition_type: str = "mixed"
    transition_duration: float = 0.5
    aspect_ratio: str = "16:9"
    color_filter: str = "none"
    randomize_clips: bool = True


@app.post("/api/upload")
async def upload_files(
    audio: Optional[UploadFile] = File(None),
    videos: List[UploadFile] = File([])
):
    """Upload audio and video files to MinIO storage and register in PostgreSQL DB."""
    db = SessionLocal()
    saved_audio = None
    saved_videos = []

    try:
        if audio:
            ext = Path(audio.filename).suffix.lower() or ".mp3"
            
            # Check if user uploaded a video file into the audio zone to extract audio
            if ext in [".mp4", ".mov", ".avi", ".webm", ".mkv"]:
                temp_vid_name = f"temp_vid_{uuid.uuid4().hex[:8]}{ext}"
                temp_vid_path = UPLOAD_DIR / temp_vid_name
                with open(temp_vid_path, "wb") as buffer:
                    shutil.copyfileobj(audio.file, buffer)
                
                audio_name = f"audio_ext_{uuid.uuid4().hex[:8]}.mp3"
                extracted_path = str(UPLOAD_DIR / audio_name)
                extract_audio_from_video(str(temp_vid_path), extracted_path)

                minio_obj = upload_file_to_minio(
                    bucket_name=BUCKET_AUDIO,
                    object_name=audio_name,
                    file_path=extracted_path,
                    content_type="audio/mpeg"
                )

                db_record = MediaFileRecord(
                    id=uuid.uuid4().hex[:10],
                    original_filename=f"Audio extracted from {audio.filename}",
                    stored_filename=audio_name,
                    file_type="audio",
                    minio_bucket=BUCKET_AUDIO,
                    minio_object_name=minio_obj
                )
                db.add(db_record)
                db.commit()

                saved_audio = {
                    "filename": audio_name,
                    "original_name": f"Extracted Audio ({audio.filename})",
                    "path": extracted_path,
                    "minio_object": minio_obj
                }
            else:
                audio_name = f"audio_{uuid.uuid4().hex[:8]}{ext}"
                local_audio_path = UPLOAD_DIR / audio_name
                with open(local_audio_path, "wb") as buffer:
                    shutil.copyfileobj(audio.file, buffer)

                minio_obj = upload_file_to_minio(
                    bucket_name=BUCKET_AUDIO,
                    object_name=audio_name,
                    file_path=str(local_audio_path),
                    content_type="audio/mpeg"
                )

                db_record = MediaFileRecord(
                    id=uuid.uuid4().hex[:10],
                    original_filename=audio.filename,
                    stored_filename=audio_name,
                    file_type="audio",
                    minio_bucket=BUCKET_AUDIO,
                    minio_object_name=minio_obj
                )
                db.add(db_record)
                db.commit()

                saved_audio = {
                    "filename": audio_name,
                    "original_name": audio.filename,
                    "path": str(local_audio_path),
                    "minio_object": minio_obj
                }

        for vid in videos:
            if vid.filename:
                ext = Path(vid.filename).suffix or ".mp4"
                video_name = f"vid_{uuid.uuid4().hex[:8]}{ext}"
                local_video_path = UPLOAD_DIR / video_name
                with open(local_video_path, "wb") as buffer:
                    shutil.copyfileobj(vid.file, buffer)

                minio_obj = upload_file_to_minio(
                    bucket_name=BUCKET_VIDEOS,
                    object_name=video_name,
                    file_path=str(local_video_path),
                    content_type="video/mp4"
                )

                db_record = MediaFileRecord(
                    id=uuid.uuid4().hex[:10],
                    original_filename=vid.filename,
                    stored_filename=video_name,
                    file_type="video",
                    minio_bucket=BUCKET_VIDEOS,
                    minio_object_name=minio_obj
                )
                db.add(db_record)
                db.commit()

                saved_videos.append({
                    "filename": video_name,
                    "original_name": vid.filename,
                    "path": str(local_video_path),
                    "minio_object": minio_obj
                })

        return {
            "status": "success",
            "audio": saved_audio,
            "videos": saved_videos
        }
    finally:
        db.close()


@app.post("/api/extract-audio")
async def extract_audio_from_clip(video_filename: str = Form(...)):
    """Extract audio track from an existing uploaded video clip."""
    local_video_path = UPLOAD_DIR / video_filename
    if not local_video_path.exists():
        try:
            download_file_from_minio(BUCKET_VIDEOS, video_filename, str(local_video_path))
        except Exception:
            raise HTTPException(status_code=404, detail="Video clip not found.")

    audio_name = f"audio_ext_{uuid.uuid4().hex[:8]}.mp3"
    extracted_audio_path = UPLOAD_DIR / audio_name

    try:
        res = extract_audio_from_video(str(local_video_path), str(extracted_audio_path))
        
        minio_obj = upload_file_to_minio(
            bucket_name=BUCKET_AUDIO,
            object_name=audio_name,
            file_path=str(extracted_audio_path),
            content_type="audio/mpeg"
        )

        db = SessionLocal()
        try:
            db_record = MediaFileRecord(
                id=uuid.uuid4().hex[:10],
                original_filename=f"Audio from {video_filename}",
                stored_filename=audio_name,
                file_type="audio",
                minio_bucket=BUCKET_AUDIO,
                minio_object_name=minio_obj
            )
            db.add(db_record)
            db.commit()
        finally:
            db.close()

        return {
            "status": "success",
            "audio": {
                "filename": audio_name,
                "original_name": f"Audio from {video_filename}",
                "path": str(extracted_audio_path),
                "duration": res["duration"]
            }
        }
    except Exception as err:
        raise HTTPException(status_code=400, detail=str(err))


@app.post("/api/analyze-audio")
async def analyze_audio(audio_filename: str = Form(...), min_interval: float = Form(1.0)):
    """Analyze audio track to detect beats and tempo using peak picking."""
    audio_path = UPLOAD_DIR / audio_filename
    
    if not audio_path.exists():
        try:
            download_file_from_minio(BUCKET_AUDIO, audio_filename, str(audio_path))
        except Exception:
            raise HTTPException(status_code=404, detail="Audio file not found.")

    result = detect_beats(str(audio_path), min_interval=min_interval)
    return result


def _render_background_worker(task_id: str, request_data: RenderRequest):
    """Worker thread that updates Postgres and MinIO upon render completion."""
    def update_progress(percent: float, message: str):
        db = SessionLocal()
        try:
            task = db.query(RenderTaskRecord).filter(RenderTaskRecord.task_id == task_id).first()
            if task:
                task.progress = round(percent, 1)
                task.status_message = message
                db.commit()
        except Exception as e:
            print(f"Error updating task progress: {e}")
        finally:
            db.close()

    try:
        audio_path = str(UPLOAD_DIR / request_data.audio_filename)
        if not os.path.exists(audio_path):
            download_file_from_minio(BUCKET_AUDIO, request_data.audio_filename, audio_path)

        video_paths = []
        for vf in request_data.video_filenames:
            vp = str(UPLOAD_DIR / vf)
            if not os.path.exists(vp):
                download_file_from_minio(BUCKET_VIDEOS, vf, vp)
            video_paths.append(vp)

        output_filename = f"render_{task_id}.mp4"
        output_path = str(EXPORT_DIR / output_filename)

        res = render_beat_synced_video(
            audio_path=audio_path,
            video_paths=video_paths,
            beat_times=request_data.beat_times,
            output_path=output_path,
            transition_type=request_data.transition_type,
            transition_duration=request_data.transition_duration,
            aspect_ratio=request_data.aspect_ratio,
            color_filter=request_data.color_filter,
            randomize_clips=request_data.randomize_clips,
            progress_callback=update_progress
        )

        minio_obj = upload_file_to_minio(
            bucket_name=BUCKET_EXPORTS,
            object_name=output_filename,
            file_path=output_path,
            content_type="video/mp4"
        )

        db = SessionLocal()
        try:
            task = db.query(RenderTaskRecord).filter(RenderTaskRecord.task_id == task_id).first()
            if task:
                task.status = "completed"
                task.progress = 100.0
                task.status_message = "Render completed!"
                task.output_filename = output_filename
                task.minio_bucket = BUCKET_EXPORTS
                task.minio_object_name = minio_obj
                task.finished_at = datetime.utcnow()
                db.commit()
        finally:
            db.close()

    except Exception as err:
        db = SessionLocal()
        try:
            task = db.query(RenderTaskRecord).filter(RenderTaskRecord.task_id == task_id).first()
            if task:
                task.status = "failed"
                task.error = str(err)
                task.status_message = f"Render failed: {err}"
                task.finished_at = datetime.utcnow()
                db.commit()
        finally:
            db.close()


@app.post("/api/render")
async def start_render(req: RenderRequest):
    """Start background rendering job with DB tracking."""
    task_id = uuid.uuid4().hex[:10]

    db = SessionLocal()
    try:
        task_record = RenderTaskRecord(
            task_id=task_id,
            status="processing",
            progress=0.0,
            status_message="Initializing render task...",
            audio_filename=req.audio_filename,
            video_filenames=req.video_filenames,
            beat_times=req.beat_times,
            transition_type=req.transition_type,
            transition_duration=req.transition_duration
        )
        db.add(task_record)
        db.commit()
    finally:
        db.close()

    thread = threading.Thread(target=_render_background_worker, args=(task_id, req), daemon=True)
    thread.start()

    return {"status": "started", "task_id": task_id}


@app.get("/api/status/{task_id}")
async def get_task_status(task_id: str):
    """Fetch task status from PostgreSQL DB."""
    db = SessionLocal()
    try:
        task = db.query(RenderTaskRecord).filter(RenderTaskRecord.task_id == task_id).first()
        if not task:
            raise HTTPException(status_code=404, detail="Task ID not found.")
        
        return {
            "task_id": task.task_id,
            "status": task.status,
            "progress": task.progress,
            "status_message": task.status_message,
            "result": {
                "filename": task.output_filename,
                "minio_bucket": task.minio_bucket,
                "minio_object": task.minio_object_name
            } if task.status == "completed" else None,
            "error": task.error
        }
    finally:
        db.close()


@app.get("/api/download/{filename}")
async def download_video(filename: str):
    """Download exported video from MinIO or local export storage."""
    file_path = EXPORT_DIR / filename
    if not file_path.exists():
        try:
            download_file_from_minio(BUCKET_EXPORTS, filename, str(file_path))
        except Exception:
            raise HTTPException(status_code=404, detail="Requested file does not exist.")

    return FileResponse(path=file_path, filename=filename, media_type="video/mp4")


@app.get("/api/preview/{filename}")
async def preview_video(filename: str):
    """Stream video from MinIO or local storage for HTML5 browser preview."""
    file_path = EXPORT_DIR / filename
    if not file_path.exists():
        try:
            download_file_from_minio(BUCKET_EXPORTS, filename, str(file_path))
        except Exception:
            raise HTTPException(status_code=404, detail="Video file not found.")

    return FileResponse(path=file_path, media_type="video/mp4")


app.mount("/", StaticFiles(directory=str(STATIC_DIR), html=True), name="static")
