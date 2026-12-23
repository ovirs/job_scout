import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Index, String, text
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm.interface import Provider


class ModelPrice(Base):
    """A price the owner set for a model, in dollars per million tokens, and while it held: in
    place of the one the app ships, or for a model it ships none for. Kept once another
    replaces it, so that a call is always priced as it was when it was made."""

    __tablename__ = "model_prices"
    __table_args__ = (
        # A model has one price of the owner's at a time
        Index(
            "ix_model_prices_in_force",
            "owner_id",
            "provider",
            "model",
            unique=True,
            postgresql_where=text("ends_at IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    provider: Mapped[Provider] = mapped_column(String)
    model: Mapped[str]
    input: Mapped[Decimal]
    cache_read: Mapped[Decimal]
    cache_write: Mapped[Decimal]
    output: Mapped[Decimal]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime | None]  # null while it holds
