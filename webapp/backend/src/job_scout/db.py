from datetime import datetime

from sqlalchemy import DateTime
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
    return create_async_engine(
        settings.sqlalchemy_url,
        # A statement's error, which is logged, never quotes its parameters: one may be a key
        hide_parameters=True,
        # Compiling a query takes Postgres far longer than running any of the app's does, and
        # it compiles by its estimate of the cost, which can be wildly high (#257)
        connect_args={"options": "-c jit=off"},
    )


def create_sessionmaker(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    return async_sessionmaker(engine, expire_on_commit=False)
