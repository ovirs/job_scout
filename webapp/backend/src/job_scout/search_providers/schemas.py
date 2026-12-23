from typing import Annotated

from pydantic import BaseModel, Field

from job_scout.frequencies import Frequency
from job_scout.search_providers.fresh_runs import Options
from job_scout.search_providers.key_check import SEARCH_PROVIDER_NAMES
from job_scout.search_providers.models import (
    FRESH_RUN_PROVIDERS,
    MAX_PAGES,
    Freshness,
    FullSweepFrequency,
    SearchProvider,
    SearchProviderKey,
)
from job_scout.settings import domain as settings
from job_scout.settings.schemas import ProviderKeyRead


class FreshRunsRead(BaseModel):
    """How a Search Provider runs Fresh Runs and Full Sweeps."""

    freshness: Freshness  # how old a page a Fresh Run asks for at most; none for no filter
    full_sweep: FullSweepFrequency  # how often a Full Sweep runs, whatever the Fresh Runs


class SearchProviderRead(BaseModel):
    """A Search Provider, the owner's key for it, never in full, how often Discovery searches
    through it once it has a key, and the most pages a run reads on it."""

    search_provider: SearchProvider
    name: str
    key: ProviderKeyRead | None
    frequency: Frequency
    pages: int
    # Serper's Fresh Runs and Full Sweeps; null for one whose every run is a Full Sweep
    fresh_runs: FreshRunsRead | None

    @classmethod
    def of(
        cls,
        search_provider: SearchProvider,
        key: SearchProviderKey | None,
        frequency: Frequency,
        options: Options,
    ) -> "SearchProviderRead":
        return cls(
            search_provider=search_provider,
            name=SEARCH_PROVIDER_NAMES[search_provider],
            frequency=frequency,
            key=None
            if key is None
            else ProviderKeyRead(masked=settings.masked(key.api_key), saved_at=key.saved_at),
            pages=options.pages[search_provider],
            fresh_runs=FreshRunsRead(freshness=options.freshness, full_sweep=options.full_sweep)
            if search_provider in FRESH_RUN_PROVIDERS
            else None,
        )


class PagesSave(BaseModel):
    """The most pages of results a run reads: 10 results a page on Serper, 20 on Brave."""

    pages: Annotated[int, Field(ge=1, le=MAX_PAGES, examples=[6])]


class FreshnessSave(BaseModel):
    freshness: Freshness = Field(examples=["past_week"])


class FullSweepSave(BaseModel):
    full_sweep: FullSweepFrequency = Field(examples=["every_4_weeks"])
