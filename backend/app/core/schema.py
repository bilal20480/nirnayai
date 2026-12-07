"""Database schema management at startup.

* Tests: ``create_all`` on a fresh temporary database (fast).
* Dev / prod: Alembic ``upgrade head``, so a model change ships as a migration and existing
  databases are upgraded in place (adding a column never needs a manual rebuild again).
* A legacy dev database created before migrations were used (tables but no
  ``alembic_version``) is brought up to date once with ``create_all`` and then stamped.
"""

from __future__ import annotations

import logging
from pathlib import Path

from sqlalchemy import inspect

from app.core.db import Base, Database

log = logging.getLogger("nirnay.schema")
BACKEND = Path(__file__).resolve().parents[2]


def ensure_schema(db: Database, url: str, env: str) -> None:
    if env == "test":
        Base.metadata.create_all(db.engine)
        return
    from alembic import command
    from alembic.config import Config

    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["database_url"] = url
    tables = set(inspect(db.engine).get_table_names())
    if tables and "alembic_version" not in tables:
        log.warning("database has no migration history; creating missing tables and stamping head")
        Base.metadata.create_all(db.engine)
        command.stamp(cfg, "head")
        return
    command.upgrade(cfg, "head")
