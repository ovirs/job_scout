"""How every process connects to the database."""

import pytest
from sqlalchemy import text

from job_scout import db
from job_scout.config import Settings
from job_scout.runtime import Runtime


async def test_postgres_compiles_no_query(shared_runtime: Runtime) -> None:
    async with shared_runtime.sessions() as session:
        assert await session.scalar(text("SHOW jit")) == "off"
        await session.rollback()
        assert await session.scalar(text("SHOW jit")) == "off"


@pytest.mark.parametrize("given_in", ["the URL", "PGOPTIONS"])
async def test_the_connection_options_the_user_gave_still_hold(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, given_in: str
) -> None:
    url = settings.database_url
    if given_in == "the URL":
        url += "?options=-cstatement_timeout%3D17s"
    else:
        monkeypatch.setenv("PGOPTIONS", "-cstatement_timeout=17s")
    engine = db.create_engine(Settings(database_url=url))
    try:
        async with engine.connect() as conn:
            assert await conn.scalar(text("SHOW statement_timeout")) == "17s"
            assert await conn.scalar(text("SHOW jit")) == "off"
    finally:
        await engine.dispose()
