import uuid
from datetime import datetime

from sqlalchemy import ARRAY, CheckConstraint, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.frequencies import Frequency


class AdapterReport(Base):
    """The ETL's latest adapter report: the ATSs whose Pipelines it runs, which are the
    supported ATSs. One row at most, replaced by each report; none until the first.

    Not owned by a user: the adapters are the ETL's, the same for every owner."""

    __tablename__ = "adapter_reports"
    __table_args__ = (CheckConstraint("id = 1", name="single_report"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    adapters: Mapped[list[str]] = mapped_column(ARRAY(String))
    reported_at: Mapped[datetime]


class AtsFrequency(Base):
    """How often the owner wants Discovery to search an ATS, when they chose. Without a row,
    a supported ATS is searched every 3 days and any other not at all."""

    __tablename__ = "ats_frequencies"
    __table_args__ = (UniqueConstraint("owner_id", "ats"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    ats: Mapped[str]  # its name in the registry
    frequency: Mapped[Frequency] = mapped_column(String)
