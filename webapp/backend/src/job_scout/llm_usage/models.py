import uuid
from datetime import datetime
from decimal import Decimal
from typing import Literal

from sqlalchemy import Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm.interface import FailureKind, Provider, Step

# Every step whose calls are recorded: the LLM steps, and the Decisions calls of Screening
# and the Discovery board check
type CallStep = Step | Literal["screening", "board_check"]

# How the call went: an answer the step took, or why it was a failure. A result a check in
# code failed counts as malformed, though the Provider answered.
type CallOutcome = Literal["ok"] | FailureKind


class LlmCall(Base):
    """One call to a Provider that answered, with the tokens it reported: retries, refusals
    and malformed answers included, since they are used all the same. A call that got no
    response reports no usage, so it is left out. Never changed once recorded, except that an
    unknown cost is filled in once, when its model first gets a price."""

    __tablename__ = "llm_calls"
    __table_args__ = (
        Index("ix_llm_calls_owner_id_called_at", "owner_id", "called_at"),
        # The calls still to be given a cost, which are looked for every minute
        Index(
            "ix_llm_calls_unknown_cost",
            "owner_id",
            "provider",
            "requested_model",
            postgresql_where=text("cost IS NULL"),
        ),
        # First Runs' calls, whose cost is summed before each automatic call of one
        Index("ix_llm_calls_first_run", "owner_id", postgresql_where=text("first_run")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID]
    provider: Mapped[Provider] = mapped_column(String)
    model: Mapped[str]  # the id the Provider reported back
    # The id it was asked for, which its price goes by; for a call from before prices were
    # kept, the one reported back
    requested_model: Mapped[str]
    effort: Mapped[str | None]  # in the Provider's own names; null for its default, or none
    step: Mapped[CallStep] = mapped_column(String)
    called_at: Mapped[datetime]  # when it was sent
    outcome: Mapped[CallOutcome] = mapped_column(String)
    # The Job Posting it was about, if any: not a Clipping, nor a location's search words.
    # Not a foreign key: recording a call never waits for a lock someone holds on the
    # posting, as the user starting an Application does while the LLM answers
    job_posting_id: Mapped[int | None] = mapped_column(index=True)
    # The Clipping it read, which is no posting yet; not a foreign key, for the same reason.
    # Null too on a call from before it was kept that several Clippings could have made
    clipping_id: Mapped[int | None] = mapped_column(index=True)
    # The Watchlist entry whose board it checked, for a board check alone; not a foreign key,
    # for the same reason
    watchlist_entry_id: Mapped[int | None]
    # Whether the app started its work by itself (see Automatic work in the glossary)
    automatic: Mapped[bool]
    # Whether it was automatic work on a First Run company's first pull: its board check, or
    # work on one of the postings it brought in
    first_run: Mapped[bool]

    # As the Provider reported them; `input_tokens` without what was read from the cache
    input_tokens: Mapped[int]
    cache_read_tokens: Mapped[int]
    cache_write_tokens: Mapped[int | None]  # null when the Provider does not count them
    output_tokens: Mapped[int]

    # What it cost in dollars, at its model's price when it was made; 0 for a Decisions call made
    # on Google's free tier; null while unknown, its model having had no price yet, which is not
    # the same as 0
    cost: Mapped[Decimal | None]
