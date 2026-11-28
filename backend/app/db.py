"""Database engine, session factory and FastAPI dependency."""
from __future__ import annotations

from typing import Iterator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.core.config import settings


class Base(DeclarativeBase):
    pass


def _make_engine(url: str):
    if url.startswith("sqlite"):
        from pathlib import Path

        Path(url.replace("sqlite:///", "")).parent.mkdir(parents=True, exist_ok=True)
        engine = create_engine(url, connect_args={"check_same_thread": False})

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # enforce foreign keys in SQLite
            dbapi_conn.execute("PRAGMA foreign_keys=ON")

        return engine
    # prepare_threshold=None: no server-side prepared statements, so the app also works
    # behind PgBouncer/Supavisor transaction poolers (Supabase, Neon, RDS Proxy)
    return create_engine(url, pool_pre_ping=True, pool_size=10, max_overflow=20, pool_recycle=1800,
                         connect_args={"prepare_threshold": None} if "+psycopg" in url else {})


engine = _make_engine(settings.database_url)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    """Bring the schema to the latest Alembic revision (also used at app/worker start)."""
    import logging
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy import inspect

    import app.models  # noqa: F401  register tables

    backend = Path(__file__).resolve().parents[1]
    tables = set(inspect(engine).get_table_names())
    if "chat_sessions" in tables and "alembic_version" not in tables:
        if engine.dialect.name != "sqlite":
            raise RuntimeError("Database has tables but no Alembic version; run 'alembic stamp' after checking the schema.")
        # a development database from before migrations existed: keep it aside, start fresh
        import time

        engine.dispose()
        db_file = Path(engine.url.database)
        db_file.rename(db_file.with_name(f"{db_file.stem}.legacy-{int(time.time())}{db_file.suffix}"))
        logging.getLogger(__name__).warning("Moved pre-migration dev database aside: %s", db_file)

    cfg = Config(str(backend / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend / "migrations"))
    cfg.attributes["configure_logger"] = False
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "head")
