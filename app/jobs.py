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


def _task_is_terminal(task_id: str) -> bool:
    db = SessionLocal()
    try:
        task = db.query(RenderTaskRecord).filter(
            RenderTaskRecord.task_id == task_id).first()
        return task is None or task.status in TERMINAL_STATES
    finally:
        db.close()


def _execute_render(task_id: str, payload: Dict[str, Any]) -> None:
    from app.video_processor import render_beat_synced_video

    def update_progress(percent: float, message: str):
        _update_task(task_id, progress=round(percent, 1), status_message=message)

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

    # If the soundtrack was extracted from one of the clips, lock that clip's
    # cuts to the audio timeline so speech/subtitles stay in sync.
    sync_name = payload.get("sync_source")
    sync_index = (payload["video_filenames"].index(sync_name)
                  if sync_name in payload["video_filenames"] else None)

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
        beat_effect=payload.get("beat_effect", "none"),
        speed_ramp=payload.get("speed_ramp", False),
        smart_selection=payload.get("smart_selection", True),
        sync_source_index=sync_index,
        master_weight=payload.get("master_weight", 0.6),
        unique_broll=payload.get("unique_broll", True),
        clip_order=payload.get("clip_order"),
        text_overlay=payload.get("text_overlay"),
        audio_volume=payload.get("audio_volume", 1.0),
        audio_fade_in=payload.get("audio_fade_in", 0.0),
        audio_fade_out=payload.get("audio_fade_out", 0.8),
        bg_mode=payload.get("bg_mode", "none"),
        bg_color=payload.get("bg_color", "#0f172a"),
        chroma_color=payload.get("chroma_color", "#00FF00"),
        bg_target=payload.get("bg_target", "master_only"),
        bg_image_filename=payload.get("bg_image_filename"),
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


def run_render_task(task_id: str, payload: Dict[str, Any]) -> None:
    """Execute one render job end to end, with transparent retries.

    Runs in a worker process (local backend) or an RQ worker (Redis backend).
    Must stay a module-level function: both backends resolve it by import path.
    """
    if _task_is_terminal(task_id):
        return

    attempts = 1 + max(0, int(os.getenv("RENDER_RETRIES", "1")))
    for attempt in range(1, attempts + 1):
        _update_task(task_id, status="processing",
                     status_message="Preparing media files..." if attempt == 1
                     else f"Retrying render (attempt {attempt}/{attempts})...")
        try:
            _execute_render(task_id, payload)
            return
        except Exception as err:
            if _task_is_terminal(task_id):  # canceled mid-flight
                return
            if attempt < attempts:
                print(f"Render {task_id} attempt {attempt} failed, retrying: {err}")
                continue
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
        return _mark_canceled_in_db(task_id)

    def shutdown(self) -> None:
        with self._lock:
            procs = list(self._procs.values())
        for proc in procs:
            if proc.is_alive():
                proc.terminate()
        self._pool.shutdown(wait=False, cancel_futures=True)


class RQJobManager:
    """Distributed render queue on Redis via RQ.

    The API enqueues; dedicated worker containers (`rq worker renders`) execute
    `run_render_task` and scale horizontally. Selected when REDIS_URL is set.
    """

    def __init__(self, redis_url: str):
        import redis
        from rq import Queue
        self._redis = redis.from_url(redis_url)
        self._redis.ping()
        self._queue = Queue(
            "renders", connection=self._redis,
            default_timeout=int(os.getenv("RENDER_TIMEOUT", "7200")))

    def submit(self, task_id: str, payload: Dict[str, Any]) -> None:
        self._queue.enqueue(
            "app.jobs.run_render_task", task_id, payload,
            job_id=task_id, result_ttl=86400, failure_ttl=86400)

    def cancel(self, task_id: str) -> bool:
        try:
            from rq.command import send_stop_job_command
            from rq.job import Job
            job = Job.fetch(task_id, connection=self._redis)
            if job.is_started:
                send_stop_job_command(self._redis, task_id)
            else:
                job.cancel()
        except Exception as err:
            print(f"RQ cancel warning for {task_id}: {err}")
        return _mark_canceled_in_db(task_id)

    def shutdown(self) -> None:
        pass


def create_job_manager():
    """Pick the queue backend: RQ when REDIS_URL is set, else the local pool."""
    redis_url = os.getenv("REDIS_URL")
    if redis_url:
        try:
            manager = RQJobManager(redis_url)
            print(f"Render queue: RQ on {redis_url}")
            return manager
        except Exception as err:
            print(f"Redis unavailable ({err}); using local render workers.")
    return RenderJobManager()


def _mark_canceled_in_db(task_id: str) -> bool:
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


def reap_stale_tasks() -> int:
    """Mark tasks left 'queued'/'processing' by a previous run as failed.

    Only valid with the local backend — with RQ, jobs live in Redis and keep
    running in worker containers across API restarts (use reap_ancient_tasks
    for those).
    """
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


def reap_ancient_tasks(max_age_hours: float = 3.0) -> int:
    """Fail tasks stuck in an active state far longer than any render takes."""
    from datetime import timedelta
    cutoff = datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    db = SessionLocal()
    try:
        stuck = db.query(RenderTaskRecord).filter(
            RenderTaskRecord.status.in_(["queued", "processing"]),
            RenderTaskRecord.created_at < cutoff).all()
        for task in stuck:
            task.status = "failed"
            task.error = f"Timed out after {max_age_hours}h."
            task.status_message = "Render timed out."
            task.finished_at = datetime.now(timezone.utc)
        db.commit()
        return len(stuck)
    except Exception as err:
        print(f"Ancient task reaper warning: {err}")
        return 0
    finally:
        db.close()
