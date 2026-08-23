"""Migration entry point: `python -m app.migrate`.

- Fresh database: runs `alembic upgrade head`.
- Database created by earlier create_all deployments (tables exist, no
  alembic_version): stamps head so future revisions apply cleanly.
- Already-versioned database: upgrades to head.
"""
import os
import sys

import sqlalchemy as sa
from alembic import command
from alembic.config import Config

from app.database import engine

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def main() -> int:
    config = Config(os.path.join(BASE_DIR, "alembic.ini"))
    config.set_main_option("script_location", os.path.join(BASE_DIR, "alembic"))

    inspector = sa.inspect(engine)
    has_app_tables = inspector.has_table("render_tasks")
    has_version_table = inspector.has_table("alembic_version")

    if has_app_tables and not has_version_table:
        print("Existing unversioned schema detected; stamping alembic head.")
        command.stamp(config, "head")
        # Additive columns introduced since that deployment still need syncing.
        from app.database import init_db
        init_db()
    else:
        command.upgrade(config, "head")
    return 0


if __name__ == "__main__":
    sys.exit(main())
