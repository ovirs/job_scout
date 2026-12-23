import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm.interface import Provider

# Why automatic work waits: a Provider refuses calls because of the account (no credit, a
# spending limit, a bad key); a Provider's Monthly Cap is reached; the First Run Budget is; or a
# model has no price, so what its calls cost is unknown
WaitReason = Literal["account", "monthly_cap", "first_run_budget", "no_price"]


class Wait(Base):
    """One reason automatic work waits, for as long as it holds: no automatic call it covers
    is made, and the runs it held resume once it is lifted. User-started work never waits.

    A Provider's reasons cover its calls; the First Run Budget covers every Provider's calls
    for First Runs; and a missing price covers its model's calls alone. For an account refusal
    one call is tried once `next_try_at` comes, and the wait is lifted once a call to the
    Provider sent after its latest refusal goes through.
    """

    __tablename__ = "waits"
    __table_args__ = (
        UniqueConstraint(
            "owner_id", "reason", "provider", "model", postgresql_nulls_not_distinct=True
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    reason: Mapped[WaitReason] = mapped_column(String)
    # The Provider whose calls it covers; null for the First Run Budget, which covers them all
    provider: Mapped[Provider | None] = mapped_column(String)
    # The model with no price; null for the other reasons, which cover every model's calls
    model: Mapped[str | None]
    # What the Provider said, for an account refusal: the latest refusal's words
    detail: Mapped[str | None]
    since: Mapped[datetime]
    # When the Provider last refused a call, for an account refusal: only a call sent after
    # it that goes through lifts the wait
    refused_at: Mapped[datetime | None]
    # When one call is tried again, for an account refusal; null for the other reasons. Due
    # while the call tried last is still under way, it is tried once that one is refused.
    next_try_at: Mapped[datetime | None]
