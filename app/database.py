import os
import json
from datetime import datetime, timezone
from sqlalchemy import create_engine, Column, String, Float, DateTime, Text, JSON
from sqlalchemy.orm import declarative_base, sessionmaker, Session
from sqlalchemy.pool import StaticPool

# Environment variable configuration for PostgreSQL
DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgrespassword@localhost:5432/beatsync_db")

# Fallback to SQLite for local standalone testing if PostgreSQL is not available
if DATABASE_URL.startswith("sqlite"):
    engine = create_engine(
        DATABASE_URL,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool
    )
else:
    engine = create_engine(DATABASE_URL, pool_pre_ping=True)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
Base = declarative_base()


def utc_now():
    return datetime.now(timezone.utc)


class MediaFileRecord(Base):
    __tablename__ = "media_files"

    id = Column(String, primary_key=True)
    original_filename = Column(String, nullable=False)
    stored_filename = Column(String, nullable=False)
    file_type = Column(String, nullable=False)  # 'audio' or 'video'
    minio_bucket = Column(String, nullable=False)
    minio_object_name = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), default=utc_now)


class RenderTaskRecord(Base):
    __tablename__ = "render_tasks"

    task_id = Column(String, primary_key=True)
    status = Column(String, nullable=False, default="processing")  # processing, completed, failed
    progress = Column(Float, default=0.0)
    status_message = Column(Text, default="Initializing...")
    audio_filename = Column(String, nullable=False)
    video_filenames = Column(JSON, nullable=False)
    beat_times = Column(JSON, nullable=False)
    transition_type = Column(String, default="crossfade")
    transition_duration = Column(Float, default=0.5)
    output_filename = Column(String, nullable=True)
    minio_bucket = Column(String, nullable=True)
    minio_object_name = Column(String, nullable=True)
    error = Column(Text, nullable=True)
    created_at = Column(DateTime(timezone=True), default=utc_now)
    finished_at = Column(DateTime(timezone=True), nullable=True)


def init_db():
    """Initialize database tables."""
    try:
        Base.metadata.create_all(bind=engine)
    except Exception as err:
        print(f"Database initialization warning: {err}")


# Auto-initialize database schema on module load
init_db()


def get_db():
    """Dependency session generator."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
