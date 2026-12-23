from collections.abc import Iterable
from datetime import datetime
from typing import Annotated, Self

from pydantic import BaseModel, BeforeValidator, Field, model_validator

from job_scout.fields import NonBlank
from job_scout.frequencies import Frequency
from job_scout.llm_runs.models import RunStatus
from job_scout.llm_runs.schemas import LlmRunFailureRead
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.models import (
    LocationSearchWordsRun,
    ScreeningRulesLocation,
    ScreeningRulesTitle,
)
from job_scout.screening_rules.search_words import MAX_SEARCH_WORDS


def _blank_as_none(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        return None
    return value.strip() if isinstance(value, str) else value


class FocusSave(BaseModel):
    centres_on: NonBlank = Field(examples=["backend work on APIs and data services"])
    # Optional, but worth writing; blank is left out
    is_not: Annotated[str | None, BeforeValidator(_blank_as_none)] = Field(
        default=None, examples=["a specialized subfield such as infrastructure"]
    )


class TargetTitleSave(BaseModel):
    # An existing Target Title's id, to keep it; left out for a new one
    id: int | None = None
    title: NonBlank = Field(examples=["Staff Software Engineer"])
    focuses: list[FocusSave] = []


class AcceptableLocationSave(BaseModel):
    # An existing Acceptable Location's id, to keep it; left out for a new one
    id: int | None = None
    location: NonBlank = Field(examples=["remote in US"])
    # Left out, or null, the app keeps the stored ones while the location reads the same,
    # and the LLM writes them for a new or reworded location
    search_words: list[NonBlank] | None = Field(
        default=None, max_length=MAX_SEARCH_WORDS, examples=[["remote", "United States"]]
    )

    @model_validator(mode="after")
    def _no_repeated_words(self) -> Self:
        if self.search_words is not None:
            _no_repeats("search word", self.search_words)
        return self


class ScreeningRulesSave(BaseModel):
    """The whole set, as the new version holds it: a Target Title or Acceptable Location
    left out is removed."""

    target_titles: list[TargetTitleSave] = []
    acceptable_locations: list[AcceptableLocationSave] = []

    @model_validator(mode="after")
    def _no_repeated_entries(self) -> Self:
        _no_repeats("Target Title", (entry.title for entry in self.target_titles))
        _no_repeats("Acceptable Location", (entry.location for entry in self.acceptable_locations))
        return self

    def titles(self) -> list[screening_rules.TitleToSave]:
        return [
            screening_rules.TitleToSave(
                id=entry.id,
                title=entry.title,
                focuses=[
                    screening_rules.Focus(centres_on=focus.centres_on, is_not=focus.is_not)
                    for focus in entry.focuses
                ],
            )
            for entry in self.target_titles
        ]

    def locations(self) -> list[screening_rules.LocationToSave]:
        return [
            screening_rules.LocationToSave(
                id=entry.id, location=entry.location, search_words=entry.search_words
            )
            for entry in self.acceptable_locations
        ]


def _no_repeats(kind: str, values: Iterable[str]) -> None:
    seen: set[str] = set()
    for value in values:
        if value.casefold() in seen:
            raise ValueError(f"The {kind} {value!r} is given twice")
        seen.add(value.casefold())


class FocusRead(BaseModel):
    centres_on: str
    is_not: str | None


class TargetTitleRead(BaseModel):
    id: int  # stable across versions
    title: str
    # How often Discovery searches for it now: set apart from the versions, and daily for a
    # new title
    frequency: Frequency
    focuses: list[FocusRead]

    @classmethod
    def of(cls, entry: ScreeningRulesTitle, frequency: Frequency) -> "TargetTitleRead":
        return cls(
            id=entry.target_title_id,
            title=entry.title,
            frequency=frequency,
            focuses=[
                FocusRead(centres_on=focus.centres_on, is_not=focus.is_not)
                for focus in entry.focuses
            ],
        )


class SearchWordsRunRead(BaseModel):
    """The latest run writing a location's search words: under way, done, or failed and why."""

    status: RunStatus
    failure: LlmRunFailureRead | None

    @classmethod
    def of(cls, run: LocationSearchWordsRun) -> "SearchWordsRunRead":
        return cls(status=run.status, failure=LlmRunFailureRead.of(run))


class AcceptableLocationRead(BaseModel):
    id: int  # stable across versions
    location: str
    search_words: list[str] | None  # null until written, by the LLM or the user
    search_words_run: SearchWordsRunRead | None  # null if the LLM never wrote them

    @classmethod
    def of(
        cls, entry: ScreeningRulesLocation, run: LocationSearchWordsRun | None
    ) -> "AcceptableLocationRead":
        return cls(
            id=entry.acceptable_location_id,
            location=entry.location,
            search_words=entry.search_words,
            search_words_run=None if run is None else SearchWordsRunRead.of(run),
        )


class ScreeningRulesRead(BaseModel):
    """One version of the Screening Rules; each location shows its latest search-words run."""

    id: int
    number: int
    created_at: datetime
    target_titles: list[TargetTitleRead]
    acceptable_locations: list[AcceptableLocationRead]

    @classmethod
    def of(cls, rules: screening_rules.ScreeningRules) -> "ScreeningRulesRead":
        version = rules.version
        return cls(
            id=version.id,
            number=version.number,
            created_at=version.created_at,
            target_titles=[
                TargetTitleRead.of(entry, rules.frequencies[entry.target_title_id])
                for entry in version.target_titles
            ],
            acceptable_locations=[
                AcceptableLocationRead.of(entry, rules.runs.get(entry.acceptable_location_id))
                for entry in version.acceptable_locations
            ],
        )
