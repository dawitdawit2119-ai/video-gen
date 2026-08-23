"""Initial schema: users, projects, media_files, render_tasks.

Revision ID: 0001
Revises:
Create Date: 2026-08-23

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("email", sa.String(), nullable=False, unique=True, index=True),
        sa.Column("password_hash", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "projects",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), nullable=True, index=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("state", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("updated_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "media_files",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), nullable=True, index=True),
        sa.Column("original_filename", sa.String(), nullable=False),
        sa.Column("stored_filename", sa.String(), nullable=False),
        sa.Column("file_type", sa.String(), nullable=False),
        sa.Column("duration", sa.Float(), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("minio_bucket", sa.String(), nullable=True),
        sa.Column("minio_object_name", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True)),
    )
    op.create_table(
        "render_tasks",
        sa.Column("task_id", sa.String(), primary_key=True),
        sa.Column("user_id", sa.String(), nullable=True, index=True),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("progress", sa.Float()),
        sa.Column("status_message", sa.Text()),
        sa.Column("kind", sa.String()),
        sa.Column("audio_filename", sa.String(), nullable=False),
        sa.Column("video_filenames", sa.JSON(), nullable=False),
        sa.Column("beat_times", sa.JSON(), nullable=False),
        sa.Column("segment_clips", sa.JSON(), nullable=True),
        sa.Column("transition_type", sa.String()),
        sa.Column("transition_duration", sa.Float()),
        sa.Column("aspect_ratio", sa.String()),
        sa.Column("color_filter", sa.String()),
        sa.Column("quality", sa.String()),
        sa.Column("beat_effect", sa.String()),
        sa.Column("speed_ramp", sa.Boolean()),
        sa.Column("smart_selection", sa.Boolean()),
        sa.Column("seed", sa.Integer(), nullable=True),
        sa.Column("output_filename", sa.String(), nullable=True),
        sa.Column("minio_bucket", sa.String(), nullable=True),
        sa.Column("minio_object_name", sa.String(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
    )


def downgrade() -> None:
    op.drop_table("render_tasks")
    op.drop_table("media_files")
    op.drop_table("projects")
    op.drop_table("users")
