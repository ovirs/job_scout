import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm.interface import Provider


class ModelPrice(Base):
    """The owner's own price for one model, in dollars per million tokens, in place of the
    shipped one or where none ships. Changing it overwrites the row: each call keeps the cost
    it was saved with."""

    __tablename__ = "model_prices"
    __table_args__ = (UniqueConstraint("owner_id", "provider", "model"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    provider: Mapped[Provider] = mapped_column(String)
    model: Mapped[str]
    input: Mapped[Decimal]
    cache_read: Mapped[Decimal]
    cache_write: Mapped[Decimal]
    output: Mapped[Decimal]
    saved_at: Mapped[datetime]
