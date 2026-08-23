"""Track which video an extracted audio came from (sync-preserving cuts).

Revision ID: 0002
Revises: 0001
Create Date: 2026-08-23

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: Union[str, None] = "0001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("media_files",
                  sa.Column("source_video", sa.String(), nullable=True))


def downgrade() -> None:
    op.drop_column("media_files", "source_video")
