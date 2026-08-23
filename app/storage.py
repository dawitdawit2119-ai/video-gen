import os
from datetime import timedelta
from typing import Optional

import urllib3
from minio import Minio

MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "localhost:9000")
# Endpoint the user's browser can reach (differs from MINIO_ENDPOINT inside
# Docker, where the internal hostname is not resolvable by the browser).
MINIO_PUBLIC_ENDPOINT = os.getenv("MINIO_PUBLIC_ENDPOINT", "")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "minioadmin")
MINIO_SECURE = os.getenv("MINIO_SECURE", "false").lower() == "true"

BUCKET_AUDIO = "audio-uploads"
BUCKET_VIDEOS = "video-uploads"
BUCKET_EXPORTS = "rendered-videos"

_minio_client: Optional[Minio] = None
_public_client: Optional[Minio] = None


def get_minio_client() -> Minio:
    global _minio_client
    if _minio_client is None:
        _minio_client = Minio(
            endpoint=MINIO_ENDPOINT,
            access_key=MINIO_ACCESS_KEY,
            secret_key=MINIO_SECRET_KEY,
            secure=MINIO_SECURE,
            # Fail fast when MinIO is unreachable so degraded (local-disk)
            # mode stays responsive instead of stalling on retries.
            http_client=urllib3.PoolManager(
                timeout=urllib3.Timeout(connect=3, read=60),
                retries=urllib3.Retry(total=1, backoff_factor=0.2),
            ),
        )
    return _minio_client


def _get_public_client() -> Minio:
    """Client used only to sign URLs with the browser-reachable host."""
    global _public_client
    if not MINIO_PUBLIC_ENDPOINT:
        return get_minio_client()
    if _public_client is None:
        _public_client = Minio(
            endpoint=MINIO_PUBLIC_ENDPOINT,
            access_key=MINIO_ACCESS_KEY,
            secret_key=MINIO_SECRET_KEY,
            secure=MINIO_SECURE,
        )
    return _public_client


def init_minio():
    """Ensure MinIO buckets exist on startup (best-effort)."""
    try:
        client = get_minio_client()
        for bucket in [BUCKET_AUDIO, BUCKET_VIDEOS, BUCKET_EXPORTS]:
            if not client.bucket_exists(bucket):
                client.make_bucket(bucket)
                print(f"MinIO bucket created: {bucket}")
    except Exception as err:
        print(f"MinIO initialization warning (is MinIO running?): {err}")


def upload_file_to_minio(bucket_name: str, object_name: str, file_path: str,
                         content_type: str = "application/octet-stream") -> str:
    """Upload a local file to MinIO object storage."""
    client = get_minio_client()
    if not client.bucket_exists(bucket_name):
        client.make_bucket(bucket_name)
    client.fput_object(
        bucket_name=bucket_name,
        object_name=object_name,
        file_path=file_path,
        content_type=content_type,
    )
    return object_name


def try_upload_to_minio(bucket_name: str, object_name: str, file_path: str,
                        content_type: str = "application/octet-stream") -> Optional[str]:
    """Best-effort upload: the app keeps working (local disk only) if MinIO is down."""
    try:
        return upload_file_to_minio(bucket_name, object_name, file_path, content_type)
    except Exception as err:
        print(f"MinIO upload skipped for {object_name}: {err}")
        return None


def download_file_from_minio(bucket_name: str, object_name: str, dest_path: str) -> str:
    """Download an object from MinIO to a local filesystem path."""
    client = get_minio_client()
    parent = os.path.dirname(dest_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    client.fget_object(bucket_name=bucket_name, object_name=object_name,
                       file_path=dest_path)
    return dest_path


def presigned_url(bucket_name: str, object_name: str,
                  expires_hours: int = 6) -> Optional[str]:
    """Browser-usable presigned GET URL, or None when unavailable."""
    try:
        client = get_minio_client()
        if not client.bucket_exists(bucket_name):
            return None
        client.stat_object(bucket_name, object_name)
        return _get_public_client().presigned_get_object(
            bucket_name, object_name, expires=timedelta(hours=expires_hours)
        )
    except Exception:
        return None
