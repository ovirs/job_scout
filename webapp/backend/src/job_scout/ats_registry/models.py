from datetime import datetime

from sqlalchemy import ARRAY, CheckConstraint, String
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base


class AdapterReport(Base):
    """The ETL's latest adapter report: the ATSs whose Pipelines it runs, which are the
    supported ATSs. One row at most, replaced by each report; none until the first.

    Not owned by a user: the adapters are the ETL's, the same for every owner."""

    __tablename__ = "adapter_reports"
    __table_args__ = (CheckConstraint("id = 1", name="single_report"),)

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    adapters: Mapped[list[str]] = mapped_column(ARRAY(String))
    reported_at: Mapped[datetime]
