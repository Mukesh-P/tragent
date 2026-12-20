from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


_settings = get_settings()

engine = create_engine(
    _settings.database_url,
    connect_args={"check_same_thread": False}
    if _settings.database_url.startswith("sqlite")
    else {},
    future=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)


def init_db() -> None:
    """Create all tables, then add any columns missing from an older database.

    SQLite has no real migration story and `create_all` never ALTERs an existing
    table, so a schema change would otherwise silently break a database that
    already holds collected data. This adds what's missing and leaves the rest
    alone — enough for a single-file local database, and honest about its limits:
    it adds columns, it does not rename, retype or drop them.
    """
    from . import models  # noqa: F401  (register mappers)

    Base.metadata.create_all(bind=engine)

    if not _settings.database_url.startswith("sqlite"):
        return

    from sqlalchemy import text

    with engine.begin() as conn:
        for table in Base.metadata.sorted_tables:
            existing = {
                row[1]
                for row in conn.execute(text(f'PRAGMA table_info("{table.name}")'))
            }
            if not existing:
                continue
            for column in table.columns:
                if column.name in existing:
                    continue
                ddl = column.type.compile(dialect=engine.dialect)
                default = ""
                if column.default is not None and column.default.is_scalar:
                    value = column.default.arg
                    literal = (
                        f"'{value}'" if isinstance(value, str)
                        else str(int(value)) if isinstance(value, bool)
                        else str(value)
                    )
                    default = f" DEFAULT {literal}"
                conn.execute(
                    text(f'ALTER TABLE "{table.name}" '
                         f'ADD COLUMN "{column.name}" {ddl}{default}')
                )

        # WAL keeps the watcher writing while the API reads.
        conn.execute(text("PRAGMA journal_mode=WAL"))


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transactional scope — commits on success, rolls back on error."""
    session = SessionLocal()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_db() -> Iterator[Session]:
    """FastAPI dependency."""
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
