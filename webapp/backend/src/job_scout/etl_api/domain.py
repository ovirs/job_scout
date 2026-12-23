"""What the ETL-facing contract adds to the packages it feeds: who may call it, and what a
board snapshot does across Discovery's rejection gate, the Watchlist and the Job Postings.

The caller is the ETL, presenting the service credential that the webapp API and Airflow
share through their environment. It is not a user login.
"""

import secrets
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import procrastinate
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.board_checks import domain as board_checks
from job_scout.board_checks.domain import Board
from job_scout.board_checks.tasks import BOARD_CHECK
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.domain import PulledPosting, Stored
from job_scout.watchlist import pulls


def authorised(configured: SecretStr | None, presented: str | None) -> bool:
    """Whether the presented credential is the configured one. With none configured, no
    request is."""
    if configured is None or presented is None:
        return False
    expected = configured.get_secret_value().encode()
    if not expected:
        return False  # an empty credential is no credential
    return secrets.compare_digest(presented.encode(), expected)


@dataclass(frozen=True)
class Ingested:
    """What a board snapshot came to: with nothing stored, all zeros."""

    stored: Stored = Stored(new=0, changed=0, unchanged=0, reopened=0)
    closed: int = 0  # open postings it no longer contains
    # Whether its postings were taken in; or Discovery rejected the company; or its board could
    # not be checked yet, and waits for its next pull
    board: Literal["ingested", "rejected", "undecided"] = "ingested"


async def ingest_snapshot(
    session: AsyncSession,
    task_queue: procrastinate.App,
    *,
    owner_id: uuid.UUID,
    ats: str,
    ats_board: str,
    pull_id: str,
    complete: bool,
    board_name: str | None,
    postings: Sequence[PulledPosting],
) -> Ingested:
    """Store every posting of a pulled board (ADR 0002), close those it no longer contains
    when the snapshot allows, and record the pull as a success; the caller commits. New
    postings are left unscreened. Raises `pulls.NotWatched`, storing nothing. A retry
    of a pull already stored changes nothing, so it cannot undo what the user did since.

    The first of a company Discovery found is checked before (see `board_checks`), which may
    take a while, and commits what it comes to; none of its postings are stored unless the
    company is accepted."""
    verdict = await board_checks.check(
        session,
        task_queue,
        BOARD_CHECK,
        owner_id=owner_id,
        pull_id=pull_id,
        board=Board(ats=ats, ats_board=ats_board, name=board_name, postings=postings),
    )
    if verdict != "take_in":
        return Ingested(board=verdict)
    now = datetime.now(UTC)
    entry = await pulls.active_entry(session, owner_id=owner_id, ats=ats, ats_board=ats_board)
    if pulls.already_stored(entry, pull_id):
        return Ingested()
    before = await job_postings.lock_board(session, owner_id=owner_id, ats=ats, ats_board=ats_board)
    # The postings of the first pull of a company found during its ATS's First Run belong to
    # that First Run, however late their work runs
    in_first_run = entry.in_first_run and pulls.first_snapshot(entry)
    await pulls.record_success(session, entry, pull_id=pull_id, board_name=board_name, now=now)
    open_before = [posting for posting in before if posting.closed_at is None]
    stored = job_postings.store_pulled(
        session,
        before,
        postings,
        owner_id=owner_id,
        ats=ats,
        ats_board=ats_board,
        company=entry.company_name,
        now=now,
        in_first_run=in_first_run,
    )
    contained = {posting.ats_posting_id for posting in postings}
    missing = [posting for posting in open_before if posting.ats_posting_id not in contained]
    if not pulls.closes_missing(
        entry,
        complete=complete,
        empty=not postings,
        open_postings=len(open_before),
    ):
        missing = []
    for posting in missing:
        job_postings.close(posting, at=now)
    return Ingested(stored=stored, closed=len(missing))
