from datetime import datetime

from sqlalchemy import DateTime, event
from sqlalchemy.engine.interfaces import DBAPIConnection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

from job_scout.config import Settings


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime(timezone=True)}


def create_engine(settings: Settings) -> AsyncEngine:
    # A statement's error, which is logged, never quotes its parameters: one may be a key
    engine = create_async_engine(settings.sqlalchemy_url, hide_parameters=True)
    event.listen(engine.sync_engine, "connect", _turn_off_jit)
    return engine


def _turn_off_jit(connection: DBAPIConnection, _record: object) -> None:
    """Have Postgres compile no query of a new connection: that takes far longer than running
    any of the app's does, and Postgres decides it by its estimate of the cost, which can be
    wildly high. Set here, as the connection's `options` would replace the user's own."""
    cursor = connection.cursor()
    cursor.execute("SET jit = off")
    cursor.close()
    connection.commit()  # a rollback would undo it


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
