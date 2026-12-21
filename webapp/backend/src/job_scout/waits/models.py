import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm.interface import Provider

# Why automatic work waits: a Provider refuses calls because of the account (no credit, a
# spending limit, a bad key); a Provider's Monthly Cap is reached; or the First Run Budget is
WaitReason = Literal["account", "monthly_cap", "first_run_budget"]


class Wait(Base):
    """One reason automatic work waits, for as long as it holds: no automatic call it covers
    is made, and the runs it held resume once it is lifted. User-started work never waits.

    A Provider's reasons cover its calls; the First Run Budget covers every Provider's calls
    for First Runs. For an account refusal one call is tried at `next_try_at`, and the wait
    is lifted once a call to the Provider goes through.
    """

    __tablename__ = "waits"
    __table_args__ = (
        UniqueConstraint("owner_id", "reason", "provider", postgresql_nulls_not_distinct=True),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    reason: Mapped[WaitReason] = mapped_column(String)
    # The Provider whose calls it covers; null for the First Run Budget, which covers them all
    provider: Mapped[Provider | None] = mapped_column(String)
    # What the Provider said, for an account refusal: the latest refusal's words
    detail: Mapped[str | None]
    since: Mapped[datetime]
    # When one call is tried again, for an account refusal; null for the other reasons
    next_try_at: Mapped[datetime | None]
