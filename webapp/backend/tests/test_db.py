"""How every process connects to the database."""

from sqlalchemy import text

from job_scout.runtime import Runtime


async def test_postgres_compiles_no_query(shared_runtime: Runtime) -> None:
    async with shared_runtime.sessions() as session:
        assert await session.scalar(text("SHOW jit")) == "off"
