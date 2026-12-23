import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.frequencies import Frequency

# A company whose web search Discovery runs Searches on
type SearchProvider = Literal["serper", "brave"]

# In the order Discovery uses them: Serper, the default, then Brave, a second source
SEARCH_PROVIDERS: tuple[SearchProvider, ...] = ("serper", "brave")


class SearchProviderKey(Base):
    """The owner's API key for one Search Provider, as plain text (ADR 0006). Only the ETL is
    handed it in full. Replacing it overwrites the row."""

    __tablename__ = "search_provider_keys"
    __table_args__ = (UniqueConstraint("owner_id", "search_provider"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    search_provider: Mapped[SearchProvider] = mapped_column(String)
    api_key: Mapped[str]
    saved_at: Mapped[datetime]


# How often Discovery searches through each Search Provider unless the owner says
DEFAULT_FREQUENCIES: dict[SearchProvider, Frequency] = {"serper": "daily", "brave": "weekly"}


class SearchProviderFrequency(Base):
    """How often the owner wants Discovery to search through a Search Provider, when they
    chose: off pauses it without removing its key. Without a row, `DEFAULT_FREQUENCIES`."""

    __tablename__ = "search_provider_frequencies"
    __table_args__ = (UniqueConstraint("owner_id", "search_provider"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    search_provider: Mapped[SearchProvider] = mapped_column(String)
    frequency: Mapped[Frequency] = mapped_column(String)


# How old a page a Fresh Run on Serper asks for at most, as Google's `tbs=qdr:` filter sets it
type Freshness = Literal["past_day", "past_week", "past_month", "none"]

FRESHNESSES: tuple[Freshness, ...] = ("past_day", "past_week", "past_month", "none")

# The UTC days each filter looks back, at least: a month is never shorter than 28 days. None
# for no filter, which looks back as far as a Full Sweep
FRESHNESS_DAYS: dict[Freshness, int | None] = {
    "past_day": 1,
    "past_week": 7,
    "past_month": 28,
    "none": None,
}

# How often a combination runs as a Full Sweep on Serper, whatever its Fresh Runs
type FullSweepFrequency = Literal[
    "off", "every_8_weeks", "every_4_weeks", "every_2_weeks", "every_week"
]

FULL_SWEEP_FREQUENCIES: tuple[FullSweepFrequency, ...] = (
    "off",
    "every_8_weeks",
    "every_4_weeks",
    "every_2_weeks",
    "every_week",
)

# The UTC days between two Full Sweeps at each frequency, off aside
FULL_SWEEP_DAYS: dict[FullSweepFrequency, int] = {
    "every_8_weeks": 56,
    "every_4_weeks": 28,
    "every_2_weeks": 14,
    "every_week": 7,
}

# The Search Providers that run Fresh Runs: Brave's freshness filter hides most ATS results
# (#90), so every run on it is a Full Sweep
FRESH_RUN_PROVIDERS: tuple[SearchProvider, ...] = ("serper",)

DEFAULT_FRESHNESS: Freshness = "past_week"
DEFAULT_FULL_SWEEP: FullSweepFrequency = "every_4_weeks"

# The most pages of results a run reads on each Search Provider unless the owner says: 10
# results a page on Serper, 20 on Brave
DEFAULT_PAGES: dict[SearchProvider, int] = {"serper": 6, "brave": 2}

# The most pages the owner may have a run read: Brave serves no page past its tenth
MAX_PAGES = 10

# The most requests Discovery makes through each Search Provider in a calendar month (UTC)
# unless the owner says
DEFAULT_MONTHLY_CAPS: dict[SearchProvider, int] = {"serper": 2000, "brave": 900}


class SearchProviderOptions(Base):
    """How the owner wants Discovery to run on a Search Provider, where they chose: the most
    pages a run reads and, on Serper, the freshness filter of its Fresh Runs and how often a
    Full Sweep runs. Each one left null takes its default."""

    __tablename__ = "search_provider_options"
    __table_args__ = (UniqueConstraint("owner_id", "search_provider"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    search_provider: Mapped[SearchProvider] = mapped_column(String)
    pages: Mapped[int | None]
    freshness: Mapped[Freshness | None] = mapped_column(String)
    full_sweep: Mapped[FullSweepFrequency | None] = mapped_column(String)


class SearchProviderCap(Base):
    """The owner's Monthly Cap on a Search Provider, in requests, when they chose one: null
    turns it off. Without a row, `DEFAULT_MONTHLY_CAPS`."""

    __tablename__ = "search_provider_caps"
    __table_args__ = (UniqueConstraint("owner_id", "search_provider"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    search_provider: Mapped[SearchProvider] = mapped_column(String)
    monthly_cap: Mapped[int | None]


class SearchKeyCheck(Base):
    """One search request the webapp made to check a key, which the Search Provider answered,
    whether it took the key or not: it counts as use, like a Search Run's requests."""

    __tablename__ = "search_key_checks"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    search_provider: Mapped[SearchProvider] = mapped_column(String)
    checked_at: Mapped[datetime]
