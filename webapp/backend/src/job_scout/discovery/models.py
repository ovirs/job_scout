import uuid
from datetime import date, datetime
from typing import Literal

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint, func, true
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.search_providers.models import Freshness, SearchProvider
from job_scout.searches.models import RunStatus

# How many companies a day's Discovery run adds to the Watchlist, unless the owner says
DEFAULT_LIMIT_COMPANIES_PER_RUN = 50

# A Fresh Run, which asks only for pages published recently, or a Full Sweep, which asks for
# any, whenever they were published
RunKind = Literal["fresh", "full"]


class DiscoveryOptions(Base):
    """How the owner wants Discovery to run. Without a row, it adds at most
    `DEFAULT_LIMIT_COMPANIES_PER_RUN` companies a day."""

    __tablename__ = "discovery_options"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    # The most companies a day's run adds to the Watchlist; None for no limit
    limit_companies_per_run: Mapped[int | None]


class SearchRun(Base):
    """One Search run on one search host through one Search Provider, as the ETL reported it.
    Kept when its Search is soft-deleted."""

    __tablename__ = "search_runs"
    __table_args__ = (UniqueConstraint("owner_id", "run_id"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    run_id: Mapped[str]  # made by the ETL, the same on every retry of a report
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"), index=True)
    host: Mapped[str]
    search_provider: Mapped[SearchProvider] = mapped_column(String)
    kind: Mapped[RunKind] = mapped_column(String)
    # How old a page it asked for at most: none for a Full Sweep
    freshness: Mapped[Freshness] = mapped_column(String, server_default="none")
    ran_at: Mapped[datetime] = mapped_column(server_default=func.now())  # when first reported
    requests: Mapped[int]  # those the Search Provider answered, retries included
    # How many were submitted, whatever became of them; None while none were, as for a run
    # that failed with nothing found
    results: Mapped[int | None]
    companies_added: Mapped[int] = mapped_column(default=0)
    companies_over_limit: Mapped[int] = mapped_column(default=0)  # left out by the day's limit
    status: Mapped[RunStatus] = mapped_column(String)
    error: Mapped[str | None]  # why it failed, when it did
    # Whether its ATS was supported when its results were filed: only then could it add
    # companies, and so count toward ending the ATS's First Run
    ats_supported: Mapped[bool] = mapped_column(default=True, server_default=true())


class FirstRun(Base):
    """An ATS's First Run. It goes on until a day ends it, so an ATS without a row has one
    still to come or going on."""

    __tablename__ = "first_runs"
    __table_args__ = (UniqueConstraint("owner_id", "ats"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    ats: Mapped[str]
    # The UTC day that ended it, the last one it covers; None while it goes on
    ended_on: Mapped[date | None]
    # The last UTC day of it that the limit left one of the ATS's companies out, whichever
    # host it was found on
    left_out_on: Mapped[date | None]


class SearchRunLease(Base):
    """A Search Run handed out to the ETL as due, and the requests it holds of its Search
    Provider's Monthly Cap until it is reported: then its run's own requests count instead.
    One never reported goes on holding them for its month, since they may have been spent."""

    __tablename__ = "search_run_leases"
    __table_args__ = (
        UniqueConstraint("owner_id", "run_id"),
        # The leases not reported yet, as handing out and each report look them up
        Index(
            "ix_search_run_leases_open",
            "owner_id",
            "search_id",
            "host",
            "search_provider",
            postgresql_where="run_id IS NULL",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    # Made by the ETL, one per Discovery run: what it asks for again under the same one
    # replaces what it was handed and did not report
    batch_id: Mapped[str]
    search_id: Mapped[int] = mapped_column(ForeignKey("searches.id"))
    host: Mapped[str]
    search_provider: Mapped[SearchProvider] = mapped_column(String)
    kind: Mapped[RunKind] = mapped_column(String)
    max_requests: Mapped[int]  # the most the run may make, retries included
    handed_out_at: Mapped[datetime]  # the month it counts in
    # The run that reported it, by the ETL's id; None until then
    run_id: Mapped[str | None]
