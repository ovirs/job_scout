import uuid

from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base

# How many companies a day's Discovery run adds to the Watchlist, unless the owner says
DEFAULT_LIMIT_COMPANIES_PER_RUN = 50


class DiscoveryOptions(Base):
    """How the owner wants Discovery to run. Without a row, it adds at most
    `DEFAULT_LIMIT_COMPANIES_PER_RUN` companies a day."""

    __tablename__ = "discovery_options"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(unique=True)
    # The most companies a day's run adds to the Watchlist; None for no limit
    limit_companies_per_run: Mapped[int | None]
