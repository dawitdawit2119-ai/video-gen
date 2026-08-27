"""Add bg_image_filename column to render_tasks.

Revision ID: 0004
Revises: 0003
Create Date: 2026-08-27

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: Union[str, None] = "0003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("render_tasks", sa.Column("bg_image_filename", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("render_tasks", "bg_image_filename")
