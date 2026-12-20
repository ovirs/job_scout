"""The queue's tables, built by our migrations, match what the installed Procrastinate needs.

Procrastinate's schema is vendored in the Alembic revisions (0001, then a revision per
upgrade), so upgrading the library without a revision applying its new SQL migrations
fails here, before it fails every test that queues a task.
"""

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from procrastinate.schema import SchemaManager

from job_scout import migrations
from job_scout.config import Settings

# Builds a database from one SQL schema alone, and returns its URL
type BuildFrom = Callable[[str], str]

VERSIONS = Path(migrations.__file__).parent / "alembic" / "versions"

# Every Procrastinate object a schema defines, in an order that does not depend on how
# it was built: a column added by a migration sits last, not where schema.sql puts it
CATALOG = {
    "columns": """
        SELECT table_name, column_name, udt_name, column_default, is_nullable
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name LIKE 'procrastinate%'
        ORDER BY table_name, column_name
    """,
    "enums": """
        SELECT t.typname, array_agg(e.enumlabel ORDER BY e.enumsortorder)
        FROM pg_type t JOIN pg_enum e ON e.enumtypid = t.oid
        JOIN pg_namespace n ON n.oid = t.typnamespace
        WHERE n.nspname = 'public' AND t.typname LIKE 'procrastinate%'
        GROUP BY t.typname ORDER BY t.typname
    """,
    "composite types": """
        SELECT c.relname,
               array_agg(a.attname || ' ' || format_type(a.atttypid, a.atttypmod)
                         ORDER BY a.attnum)
        FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relkind = 'c' AND c.relname LIKE 'procrastinate%'
              AND a.attnum > 0 AND NOT a.attisdropped
        GROUP BY c.relname ORDER BY c.relname
    """,
    "functions": """
        SELECT p.proname, pg_get_function_identity_arguments(p.oid),
               pg_get_function_result(p.oid), p.prosrc
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public' AND p.proname LIKE 'procrastinate%'
        ORDER BY 1, 2
    """,
    "indexes": """
        SELECT indexname, indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename LIKE 'procrastinate%'
        ORDER BY indexname
    """,
    "constraints": """
        SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE conrelid::regclass::text LIKE 'procrastinate%'
        ORDER BY 1, 2
    """,
    "triggers": """
        SELECT tgrelid::regclass::text, tgname, pg_get_triggerdef(oid)
        FROM pg_trigger
        WHERE NOT tgisinternal AND tgrelid::regclass::text LIKE 'procrastinate%'
        ORDER BY 1, 2
    """,
}


def procrastinate_schema(database_url: str) -> dict[str, list[tuple[Any, ...]]]:
    with psycopg.connect(database_url) as conn:
        return {kind: conn.execute(query).fetchall() for kind, query in CATALOG.items()}


@pytest.fixture
def built_from(settings: Settings) -> Iterator[BuildFrom]:
    """Build a database from one SQL schema alone, next to the test's database."""
    names: list[str] = []

    def build(schema: str) -> str:
        name = f"{psycopg.conninfo.conninfo_to_dict(settings.database_url)['dbname']}_ref"
        name += str(len(names))
        with psycopg.connect(settings.database_url, autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {name}")
        names.append(name)
        url = psycopg.conninfo.make_conninfo(settings.database_url, dbname=name)
        with psycopg.connect(url) as conn:
            conn.execute(schema)
        return url

    yield build
    with psycopg.connect(settings.database_url, autocommit=True) as conn:
        for name in names:
            conn.execute(f"DROP DATABASE {name} WITH (FORCE)")


def test_a_migrated_database_has_the_installed_procrastinates_schema(
    settings: Settings, built_from: BuildFrom
) -> None:
    installed = built_from(SchemaManager.get_schema())

    assert procrastinate_schema(settings.database_url) == procrastinate_schema(installed)


def test_downgrading_past_the_upgrade_restores_procrastinate_3_10_and_upgrading_redoes_it(
    settings: Settings, built_from: BuildFrom
) -> None:
    schema_3_10 = (VERSIONS / "procrastinate_schema_3_10_0.sql").read_text(encoding="utf-8")
    before = procrastinate_schema(settings.database_url)

    migrations.downgrade(settings.database_url, "0022")
    assert procrastinate_schema(settings.database_url) == procrastinate_schema(
        built_from(schema_3_10)
    )

    migrations.upgrade(settings.database_url)
    assert procrastinate_schema(settings.database_url) == before


def test_downgrading_past_the_upgrade_is_refused_while_a_job_has_a_mutex_lock(
    settings: Settings,
) -> None:
    # 3.10 has no lock_mode: dropping it would lose that this job's lock is a mutex
    with psycopg.connect(settings.database_url) as conn:
        job = conn.execute(
            "INSERT INTO procrastinate_jobs (queue_name, task_name, lock, lock_mode, args)"
            " VALUES ('default', 'a_task', 'a_lock', 'mutex', '{}') RETURNING id"
        ).fetchone()
    assert job is not None

    with pytest.raises(RuntimeError, match=rf"\[{job[0]}\]"):
        migrations.downgrade(settings.database_url, "0022")
