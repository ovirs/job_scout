import uuid
from datetime import datetime

from sqlalchemy import (
    ARRAY,
    ForeignKey,
    ForeignKeyConstraint,
    String,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from job_scout.db import Base
from job_scout.frequencies import Frequency
from job_scout.llm_runs.models import LlmRun, RunStatus, failure_complete


class TargetTitle(Base):
    """A Target Title's identity, stable across versions of the Screening Rules.

    Its wording lives in the versions, so editing it keeps its id. Removing it only stamps
    `deleted_at` and leaves it out of the next version. How often Discovery searches for it
    is kept here, not in the versions: changing it is no new version, and Screening does not
    read it.
    """

    __tablename__ = "target_titles"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    deleted_at: Mapped[datetime | None]
    frequency: Mapped[Frequency] = mapped_column(String, default="daily", server_default="daily")


class AcceptableLocation(Base):
    """An Acceptable Location's identity, stable across versions of the Screening Rules, as
    a Target Title's is. Its search words are written for it, by the LLM or the user."""

    __tablename__ = "acceptable_locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    deleted_at: Mapped[datetime | None]


class ScreeningRulesVersion(Base):
    """One version of the user's Screening Rules, versioned as one set: Target Titles with
    their Focuses, and Acceptable Locations with their search words.

    Every save adds a version, and so do search words the LLM writes; a version is never
    changed afterwards. The current set is the one with the highest number.
    """

    __tablename__ = "screening_rules_versions"
    __table_args__ = (UniqueConstraint("owner_id", "number"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_id: Mapped[uuid.UUID] = mapped_column(index=True)
    number: Mapped[int]  # 1, 2, 3, ... per owner
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())

    target_titles: Mapped[list["ScreeningRulesTitle"]] = relationship(
        order_by="ScreeningRulesTitle.position", lazy="selectin"
    )
    acceptable_locations: Mapped[list["ScreeningRulesLocation"]] = relationship(
        order_by="ScreeningRulesLocation.position", lazy="selectin"
    )


class ScreeningRulesTitle(Base):
    """One Target Title in one version of the Screening Rules."""

    __tablename__ = "screening_rules_titles"

    version_id: Mapped[int] = mapped_column(
        ForeignKey("screening_rules_versions.id"), primary_key=True
    )
    target_title_id: Mapped[int] = mapped_column(ForeignKey("target_titles.id"), primary_key=True)
    position: Mapped[int]  # its place in the user's order, from 0
    title: Mapped[str]
    focuses: Mapped[list["ScreeningRulesFocus"]] = relationship(
        order_by="ScreeningRulesFocus.position", lazy="selectin"
    )


class ScreeningRulesFocus(Base):
    """One Focus of a Target Title in one version: what the work centres on and, if the user
    said, what it is not."""

    __tablename__ = "screening_rules_focuses"
    __table_args__ = (
        ForeignKeyConstraint(
            ["version_id", "target_title_id"],
            ["screening_rules_titles.version_id", "screening_rules_titles.target_title_id"],
        ),
    )

    version_id: Mapped[int] = mapped_column(primary_key=True)
    target_title_id: Mapped[int] = mapped_column(primary_key=True)
    position: Mapped[int] = mapped_column(primary_key=True)  # from 0
    centres_on: Mapped[str]
    is_not: Mapped[str | None]


class ScreeningRulesLocation(Base):
    """One Acceptable Location in one version of the Screening Rules."""

    __tablename__ = "screening_rules_locations"

    version_id: Mapped[int] = mapped_column(
        ForeignKey("screening_rules_versions.id"), primary_key=True
    )
    acceptable_location_id: Mapped[int] = mapped_column(
        ForeignKey("acceptable_locations.id"), primary_key=True
    )
    position: Mapped[int]  # its place in the user's order, from 0
    location: Mapped[str]  # the way of working and the place, as the user wrote them
    # Null until written, by the LLM or the user
    search_words: Mapped[list[str] | None] = mapped_column(ARRAY(String))


class LocationSearchWordsRun(Base, LlmRun):
    """The LLM writing the search words for an Acceptable Location, as it read when the run
    was queued: an LLM run (see `llm_runs`), a row per run, kept as history.

    Once done, its words are stored in a new version of the Screening Rules, unless the
    location was reworded or removed, or given search words, while they were written.
    """

    __tablename__ = "location_search_words_runs"
    __table_args__ = (failure_complete(),)

    task_name = "write_location_search_words"

    acceptable_location_id: Mapped[int] = mapped_column(
        ForeignKey("acceptable_locations.id"), index=True
    )
    location: Mapped[str]  # as it read when the run was queued
    status: Mapped[RunStatus] = mapped_column(String)
    search_words: Mapped[list[str] | None] = mapped_column(ARRAY(String))  # once done
