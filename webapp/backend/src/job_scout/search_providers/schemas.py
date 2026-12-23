from pydantic import BaseModel

from job_scout.frequencies import Frequency
from job_scout.search_providers.key_check import SEARCH_PROVIDER_NAMES
from job_scout.search_providers.models import SearchProvider, SearchProviderKey
from job_scout.settings import domain as settings
from job_scout.settings.schemas import ProviderKeyRead


class SearchProviderRead(BaseModel):
    """A Search Provider, the owner's key for it, never in full, and how often Discovery
    searches through it once it has a key."""

    search_provider: SearchProvider
    name: str
    key: ProviderKeyRead | None
    frequency: Frequency

    @classmethod
    def of(
        cls, search_provider: SearchProvider, key: SearchProviderKey | None, frequency: Frequency
    ) -> "SearchProviderRead":
        return cls(
            search_provider=search_provider,
            name=SEARCH_PROVIDER_NAMES[search_provider],
            frequency=frequency,
            key=None
            if key is None
            else ProviderKeyRead(masked=settings.masked(key.api_key), saved_at=key.saved_at),
        )
