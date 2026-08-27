import os
from datetime import datetime, timezone

import sqlalchemy as sa
from sqlalchemy import (JSON, BigInteger, Boolean, Column, DateTime, Float,
                        Integer, String, Text, create_engine)
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.pool import StaticPool

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql://postgres:postgrespassword@localhost:5432/beatsync_db",
)

if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def utc_now():
    return datetime.now(timezone.utc)


class UserRecord(Base):
    __tablename__ = "users"

    id = Column(String, primary_key=True)
    email = Column(String, nullable=False, unique=True, index=True)
    password_hash = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now)


class ProjectRecord(Base):
    __tablename__ = "projects"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=True, index=True)  # NULL = anonymous
    name = Column(String, nullable=False)
    state = Column(JSON, nullable=False)  # full editor state snapshot
    created_at = Column(DateTime(timezone=True), default=utc_now)
    updated_at = Column(DateTime(timezone=True), default=utc_now, onupdate=utc_now)


class MediaFileRecord(Base):
    __tablename__ = "media_files"

    id = Column(String, primary_key=True)
    user_id = Column(String, nullable=True, index=True)
    original_filename = Column(String, nullable=False)
    stored_filename = Column(String, nullable=False)
    file_type = Column(String, nullable=False)  # 'audio' or 'video'
    duration = Column(Float, nullable=True)
    size_bytes = Column(BigInteger, nullable=True)
    # For extracted audio: the stored filename of the video it came from,
    # enabling timeline-locked (lip-synced) cuts of that video at render time.
    source_video = Column(String, nullable=True)
    # Object storage is best-effort: records stay valid when MinIO is down.
    minio_bucket = Column(String, nullable=True)
    minio_object_name = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now)


class RenderTaskRecord(Base):
    __tablename__ = "render_tasks"

    task_id = Column(String, primary_key=True)
    user_id = Column(String, nullable=True, index=True)
    status = Column(String, nullable=False, default="queued")
    # queued | processing | completed | failed | canceled
    progress = Column(Float, default=0.0)
    status_message = Column(Text, default="Queued...")
    kind = Column(String, default="final")  # 'final' or 'preview'
    audio_filename = Column(String, nullable=False)
    video_filenames = Column(JSON, nullable=False)
    beat_times = Column(JSON, nullable=False)
    segment_clips = Column(JSON, nullable=True)
    transition_type = Column(String, default="mixed")
    transition_duration = Column(Float, default=0.5)
    aspect_ratio = Column(String, default="9:16")
    color_filter = Column(String, default="none")
    quality = Column(String, default="high")
    beat_effect = Column(String, default="none")
    speed_ramp = Column(Boolean, default=False)
    smart_selection = Column(Boolean, default=True)
    seed = Column(Integer, nullable=True)
    master_weight = Column(Float, default=0.6)
    unique_broll = Column(Boolean, default=True)
    clip_order = Column(JSON, nullable=True)
    text_overlay = Column(JSON, nullable=True)
    audio_volume = Column(Float, default=1.0)
    audio_fade_in = Column(Float, default=0.0)
    audio_fade_out = Column(Float, default=0.8)
    bg_mode = Column(String, default="none")
    bg_color = Column(String, default="#0f172a")
    chroma_color = Column(String, default="#00FF00")
    bg_target = Column(String, default="master_only")
    bg_image_filename = Column(String, nullable=True)
    output_filename = Column(String, nullable=True)
    minio_bucket = Column(String, nullable=True)
    minio_object_name = Column(String, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now)
    finished_at = Column(DateTime(timezone=True), nullable=True)


def _ensure_columns():
    """Add columns that exist in the models but not yet in the database.

    Minimal forward-only migration for additive schema changes; a full
    migration tool (Alembic) should replace this if the schema evolves further.
    """
    inspector = sa.inspect(engine)
    for table in Base.metadata.tables.values():
        if not inspector.has_table(table.name):
            continue
        existing = {col["name"] for col in inspector.get_columns(table.name)}
        with engine.begin() as conn:
            for column in table.columns:
                if column.name not in existing:
                    col_type = column.type.compile(engine.dialect)
                    conn.execute(sa.text(
                        f"ALTER TABLE {table.name} ADD COLUMN {column.name} {col_type}"
                    ))


def init_db():
    """Create tables and apply additive column migrations (best-effort)."""
    try:
        _ensure_columns()
        Base.metadata.create_all(bind=engine)
    except Exception as err:
        print(f"Database initialization warning (is PostgreSQL running?): {err}")


def get_db():
    """FastAPI dependency: session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
