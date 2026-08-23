import os
from pathlib import Path
from typing import Optional
from minio import Minio
from minio.error import S3Error

MINIO_ENDPOINT = os.getenv("MINIO_ENDPOINT", "localhost:9000")
MINIO_ACCESS_KEY = os.getenv("MINIO_ACCESS_KEY", "minioadmin")
MINIO_SECRET_KEY = os.getenv("MINIO_SECRET_KEY", "minioadmin")
MINIO_SECURE = os.getenv("MINIO_SECURE", "false").lower() == "true"

BUCKET_AUDIO = "audio-uploads"
BUCKET_VIDEOS = "video-uploads"
BUCKET_EXPORTS = "rendered-videos"

_minio_client: Optional[Minio] = None


def get_minio_client() -> Minio:
    global _minio_client
    if _minio_client is None:
        _minio_client = Minio(
            endpoint=MINIO_ENDPOINT,
            access_key=MINIO_ACCESS_KEY,
            secret_key=MINIO_SECRET_KEY,
            secure=MINIO_SECURE
        )
    return _minio_client


def init_minio():
    """Ensure MinIO buckets exist on startup."""
    try:
        client = get_minio_client()
        for bucket in [BUCKET_AUDIO, BUCKET_VIDEOS, BUCKET_EXPORTS]:
            if not client.bucket_exists(bucket):
                client.make_bucket(bucket)
                print(f"MinIO bucket created: {bucket}")
    except Exception as err:
        print(f"MinIO initialization warning (is MinIO running?): {err}")


def upload_file_to_minio(bucket_name: str, object_name: str, file_path: str, content_type: str = "application/octet-stream") -> str:
    """Upload local file to MinIO object storage."""
    client = get_minio_client()
    if not client.bucket_exists(bucket_name):
        client.make_bucket(bucket_name)

    client.fput_object(
        bucket_name=bucket_name,
        object_name=object_name,
        file_path=file_path,
        content_type=content_type
    )
    return object_name


def download_file_from_minio(bucket_name: str, object_name: str, dest_path: str):
    """Download object from MinIO to local filesystem path."""
    client = get_minio_client()
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    client.fget_object(
        bucket_name=bucket_name,
        object_name=object_name,
        file_path=dest_path
    )
    return dest_path


def get_minio_object_stream(bucket_name: str, object_name: str):
    """Get readable stream of object from MinIO."""
    client = get_minio_client()
    return client.get_object(bucket_name, object_name)
