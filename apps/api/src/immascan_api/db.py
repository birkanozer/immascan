import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from fastapi import Depends, Request
from sqlalchemy import URL, Engine, create_engine, event
from sqlalchemy.orm import Session


def new_id() -> str:
    return str(uuid.uuid7())


def now() -> str:
    return datetime.now(UTC).isoformat()


def make_engine(path: Path) -> Engine:
    engine = create_engine(URL.create("sqlite", database=str(path)))

    @event.listens_for(engine, "connect")
    def pragmas(conn: Any, _: Any) -> None:
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        # erased rows (face vectors, 05-compliance) are overwritten, not left in free pages
        cur.execute("PRAGMA secure_delete=ON")
        cur.execute("PRAGMA busy_timeout=5000")
        cur.close()

    return engine


def _alembic() -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    return cfg


def at_head(engine: Engine) -> bool:
    """True when the DB has every migration (the worker container runs none itself)."""
    head = ScriptDirectory.from_config(_alembic()).get_current_head()
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision() == head


def migrate(engine: Engine) -> None:
    """Upgrade to head in one transaction (SQLite DDL needs an explicit BEGIN for that)."""
    cfg = _alembic()
    # AUTOCOMMIT makes pysqlite stop opening transactions itself (isolation_level=None), the
    # recipe in SQLAlchemy's pysqlite docs; the BEGIN below then covers DDL as well as data.
    with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as conn:
        # batch migrations drop and recreate tables; with foreign keys on, dropping a parent
        # would cascade-delete its children. The pragma is a no-op inside a transaction.
        conn.exec_driver_sql("PRAGMA foreign_keys=OFF")
        try:
            conn.exec_driver_sql("BEGIN")
            try:
                cfg.attributes["connection"] = conn
                command.upgrade(cfg, "head")
                if broken := conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall():
                    raise RuntimeError(f"migration left {len(broken)} foreign key violations")
            except BaseException:
                conn.exec_driver_sql("ROLLBACK")
                raise
            conn.exec_driver_sql("COMMIT")
        finally:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")  # the connection goes back to the pool


def get_session(request: Request) -> Iterator[Session]:
    with Session(request.app.state.engine) as session:
        yield session


Db = Annotated[Session, Depends(get_session)]
