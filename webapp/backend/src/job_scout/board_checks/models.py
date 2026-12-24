from datetime import datetime

from sqlalchemy import ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from job_scout.db import Base
from job_scout.llm_runs.models import CheckedBoard, LlmRun, RunStatus, failure_complete


class BoardCheckRun(Base, LlmRun):
    """One check of the board of a company Discovery found, on Google's Gemini Decisions API:
    an LLM run (see `llm_runs`), always automatic, which the pull that read the board waits
    for. What it decides is kept on the Watchlist entry (see `watchlist.gate`).
    """

    __tablename__ = "board_check_runs"
    __table_args__ = (failure_complete(),)

    task_name = "check_board"

    watchlist_entry_id: Mapped[int] = mapped_column(ForeignKey("watchlist_entries.id"), index=True)
    status: Mapped[RunStatus] = mapped_column(String)
    # The pull that waits for it: the one that read the board, or a later one that came while
    # its worker was at it
    pull_id: Mapped[str]
    # What it asks about, kept only until it ends or its pull stops waiting for it: nothing of
    # an undecided board is stored
    summary: Mapped[str | None]
    # The thresholds as the check began, read with the model it calls (`requested_model`)
    aggregator_threshold: Mapped[float]
    it_services_threshold: Mapped[float]
    # The Watchlist entry's
    in_first_run: Mapped[bool]
    # When that pull stops waiting for it
    wanted_until: Mapped[datetime]

    def let_go(self) -> None:
        self.summary = None

    @property
    def board(self) -> CheckedBoard:
        return CheckedBoard(self.watchlist_entry_id, self.in_first_run)
