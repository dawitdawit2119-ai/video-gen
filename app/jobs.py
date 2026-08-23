"""Render job execution.

Renders run in separate OS processes (no GIL contention with the web server)
through a bounded worker pool, so a burst of requests queues instead of
exhausting memory. Jobs support cancellation, and tasks orphaned by a server
restart are reaped to 'failed' at startup instead of hanging in 'processing'
forever.

Set RENDER_EXECUTOR=sync to run jobs inline in a thread (used by tests and
minimal single-process deployments). For multi-node scale-out, this module is
the seam where a distributed queue (Celery/RQ) would slot in.
"""
import multiprocessing
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from app.database import RenderTaskRecord, SessionLocal
from app.paths import EXPORT_DIR, UPLOAD_DIR
from app.storage import (BUCKET_AUDIO, BUCKET_EXPORTS, BUCKET_VIDEOS,
                         download_file_from_minio, try_upload_to_minio)

TERMINAL_STATES = {"completed", "failed", "canceled"}


def _update_task(task_id: str, only_if_active: bool = True, **fields) -> None:
    db = SessionLocal()
    try:
        task = db.query(RenderTaskRecord).filter(
            RenderTaskRecord.task_id == task_id).first()
        if task is None:
            return
        if only_if_active and task.status in TERMINAL_STATES:
            return
        for key, value in fields.items():
            setattr(task, key, value)
        db.commit()
    except Exception as err:
        print(f"Error updating task {task_id}: {err}")
    finally:
        db.close()


def run_render_task(task_id: str, payload: Dict[str, Any]) -> None:
    """Execute one render job end to end. Runs in a worker process (or thread).

    Must stay a module-level function: worker processes are started with the
    'spawn' method and need to pickle this reference.
    """
    from app.video_processor import render_beat_synced_video

    db = SessionLocal()
    try:
        task = db.query(RenderTaskRecord).filter(
            RenderTaskRecord.task_id == task_id).first()
        if task is None or task.status in TERMINAL_STATES:
            return
    finally:
        db.close()

    _update_task(task_id, status="processing",
                 status_message="Preparing media files...")

    def update_progress(percent: float, message: str):
        _update_task(task_id, progress=round(percent, 1), status_message=message)

    try:
        audio_path = str(UPLOAD_DIR / payload["audio_filename"])
        if not os.path.exists(audio_path):
            download_file_from_minio(BUCKET_AUDIO, payload["audio_filename"], audio_path)

        video_paths = []
        for name in payload["video_filenames"]:
            path = str(UPLOAD_DIR / name)
            if not os.path.exists(path):
                download_file_from_minio(BUCKET_VIDEOS, name, path)
            video_paths.append(path)

        output_filename = f"render_{task_id}.mp4"
        output_path = str(EXPORT_DIR / output_filename)

        result = render_beat_synced_video(
            audio_path=audio_path,
            video_paths=video_paths,
            beat_times=payload["beat_times"],
            output_path=output_path,
            transition_type=payload.get("transition_type", "mixed"),
            transition_duration=payload.get("transition_duration", 0.5),
            aspect_ratio=payload.get("aspect_ratio", "16:9"),
            color_filter=payload.get("color_filter", "none"),
            randomize_clips=payload.get("randomize_clips", True),
            quality=payload.get("quality", "standard"),
            seed=payload.get("seed"),
            segment_clips=payload.get("segment_clips"),
            progress_callback=update_progress,
        )

        minio_obj = try_upload_to_minio(
            BUCKET_EXPORTS, output_filename, output_path, "video/mp4")

        _update_task(
            task_id,
            status="completed",
            progress=100.0,
            status_message="Render completed!",
            output_filename=output_filename,
            minio_bucket=BUCKET_EXPORTS if minio_obj else None,
            minio_object_name=minio_obj,
            seed=result.get("seed"),
            finished_at=datetime.now(timezone.utc),
        )
    except Exception as err:
        _update_task(
            task_id,
            status="failed",
            error=str(err),
            status_message=f"Render failed: {err}",
            finished_at=datetime.now(timezone.utc),
        )


class RenderJobManager:
    """Bounded pool of render workers with cancellation support."""

    def __init__(self, max_workers: Optional[int] = None):
        self.max_workers = max_workers or int(os.getenv("MAX_CONCURRENT_RENDERS", "2"))
        self.sync_mode = os.getenv("RENDER_EXECUTOR", "process").lower() == "sync"
        self._pool = ThreadPoolExecutor(
            max_workers=self.max_workers, thread_name_prefix="render")
        self._procs: Dict[str, multiprocessing.process.BaseProcess] = {}
        self._canceled: set = set()
        self._lock = threading.Lock()

    def submit(self, task_id: str, payload: Dict[str, Any]) -> None:
        self._pool.submit(self._run, task_id, payload)

    def _run(self, task_id: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            if task_id in self._canceled:
                return

        if self.sync_mode:
            run_render_task(task_id, payload)
            return

        ctx = multiprocessing.get_context("spawn")
        proc = ctx.Process(target=run_render_task, args=(task_id, payload), daemon=True)
        with self._lock:
            self._procs[task_id] = proc
        try:
            proc.start()
            proc.join()
        finally:
            with self._lock:
                self._procs.pop(task_id, None)

        if proc.exitcode not in (0, None):
            if task_id in self._canceled:
                _update_task(task_id, status="canceled",
                             status_message="Render canceled.",
                             finished_at=datetime.now(timezone.utc))
            else:
                _update_task(task_id, status="failed",
                             error=f"Render worker exited with code {proc.exitcode}",
                             status_message="Render process died unexpectedly.",
                             finished_at=datetime.now(timezone.utc))

    def cancel(self, task_id: str) -> bool:
        """Cancel a queued or running render. Returns True if a cancel applied."""
        with self._lock:
            self._canceled.add(task_id)
            proc = self._procs.get(task_id)

        if proc is not None and proc.is_alive():
            proc.terminate()

        db = SessionLocal()
        try:
            task = db.query(RenderTaskRecord).filter(
                RenderTaskRecord.task_id == task_id).first()
            if task is None or task.status in TERMINAL_STATES:
                return False
            task.status = "canceled"
            task.status_message = "Render canceled by user."
            task.finished_at = datetime.now(timezone.utc)
            db.commit()
            return True
        finally:
            db.close()

    def shutdown(self) -> None:
        with self._lock:
            procs = list(self._procs.values())
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
        self._pool.shutdown(wait=False, cancel_futures=True)


def reap_stale_tasks() -> int:
    """Mark tasks left 'queued'/'processing' by a previous run as failed."""
    db = SessionLocal()
    try:
        stale = db.query(RenderTaskRecord).filter(
            RenderTaskRecord.status.in_(["queued", "processing"])).all()
        for task in stale:
            task.status = "failed"
            task.error = "Interrupted by server restart."
            task.status_message = "Render interrupted by server restart."
            task.finished_at = datetime.now(timezone.utc)
        db.commit()
        return len(stale)
    except Exception as err:
        print(f"Stale task reaper warning: {err}")
        return 0
    finally:
        db.close()
