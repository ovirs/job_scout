import uuid
from datetime import datetime
from typing import Literal

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base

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
