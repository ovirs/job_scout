"""Screening Rules: the Target Titles (each with its Focuses, and how often Discovery
searches for it) and Acceptable Locations (each with its search words) the user wants,
written once for Screening and Discovery alike.

They are a User Input, versioned as one set: every save adds a new immutable version
holding the whole set, so a Screening Score can name the version that produced it. Target
Titles and Acceptable Locations keep their ids across versions; a save names an existing
one by its id, and leaves out the ones it removes. Saves are numbered one at a time.

An LLM writes the search words of a location that is new or reworded, unless the user gave
them: an LLM run (see `llm_runs`) queued by the save, which stores its words as a new
version once done. Its words are dropped if, meanwhile, the location was reworded or
removed, or the user gave it words. If it fails, the user can type the words in, or queue
it again.

Every new version, saved or holding new search words, makes the Searches: each Target
Title searched for, paired with each search word (see `searches`). How often a title is
searched for is kept with the title, outside the versions: changing it makes the Searches
again, and adds no version, so nothing is screened again. A new title is searched for daily.
"""

import uuid
from collections.abc import Iterable, Iterator, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.frequencies import Frequency
from job_scout.job_postings import domain as job_postings
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.domain import Refusal
from job_scout.screening_rules.models import (
    AcceptableLocation,
    LocationSearchWordsRun,
    ScreeningRulesFocus,
    ScreeningRulesLocation,
    ScreeningRulesTitle,
    ScreeningRulesVersion,
    TargetTitle,
)
from job_scout.searches import domain as searches
from job_scout.settings import screening as screening_settings


class NotInRules(Exception):
    """A save names a Target Title or Acceptable Location by an id that is not in the
    current Screening Rules, or names one twice; the message says which."""


class NoSuchLocation(Exception):
    """No Acceptable Location by that id is in the current Screening Rules."""


class NoSuchTitle(Exception):
    """No Target Title by that id is in the current Screening Rules."""


class HasSearchWords(Exception):
    """The Acceptable Location has its search words already: the user edits them instead."""


@dataclass(frozen=True)
class Focus:
    centres_on: str
    is_not: str | None


@dataclass(frozen=True)
class TitleToSave:
    """A Target Title as a save gives it; `id` names an existing one, None a new one."""

    id: int | None
    title: str
    focuses: Sequence[Focus]


@dataclass(frozen=True)
class LocationToSave:
    """An Acceptable Location as a save gives it; `id` names an existing one, None a new one.
    `search_words` None leaves them to the app: kept while the location reads the same,
    written by the LLM when it is new or reworded."""

    id: int | None
    location: str
    search_words: Sequence[str] | None


@dataclass(frozen=True)
class ScreeningRules:
    """A version of the Screening Rules, the latest run writing each of its locations'
    search words, if one ever did, and how often each of its titles is searched for now."""

    version: ScreeningRulesVersion
    runs: dict[int, LocationSearchWordsRun]  # by Acceptable Location id
    frequencies: dict[int, Frequency]  # by Target Title id


@dataclass(frozen=True)
class Saved:
    """A new version, and the runs it queued to write search words, which the caller commits
    and enqueues."""

    version: ScreeningRulesVersion
    runs: list[LocationSearchWordsRun]


async def save(
    session: AsyncSession,
    *,
    owner_id: uuid.UUID,
    titles: Sequence[TitleToSave],
    locations: Sequence[LocationToSave],
) -> Saved:
    """Add a new version holding exactly the titles and locations given, in their order, and
    queue a run for each location whose search words the LLM is to write. Unless it changes
    nothing Screening reads, no posting stays cleared by the rules before. Raises
    `NotInRules`, changing nothing."""
    await _lock(session, owner_id)
    current = await current_version(session, owner_id=owner_id)
    current_titles = (
        {} if current is None else {t.target_title_id: t for t in current.target_titles}
    )
    current_locations = (
        {}
        if current is None
        else {loc.acceptable_location_id: loc for loc in current.acceptable_locations}
    )
    _check_ids("Target Title", [title.id for title in titles], current_titles.keys())
    _check_ids("Acceptable Location", [loc.id for loc in locations], current_locations.keys())

    kept_titles = {title.id for title in titles}
    kept_locations = {loc.id for loc in locations}
    now = datetime.now(UTC)
    for target_title_id in current_titles.keys() - kept_titles:
        (await session.get_one(TargetTitle, target_title_id)).deleted_at = now
    for location_id in current_locations.keys() - kept_locations:
        (await session.get_one(AcceptableLocation, location_id)).deleted_at = now

    title_ids = [
        title.id or await _new_id(session, TargetTitle(owner_id=owner_id)) for title in titles
    ]
    location_ids = [
        loc.id or await _new_id(session, AcceptableLocation(owner_id=owner_id)) for loc in locations
    ]

    runs = []
    location_entries = []
    for position, (location_id, given) in enumerate(zip(location_ids, locations, strict=True)):
        previous = current_locations.get(location_id)
        words = _search_words(previous, given)
        if words is None and (previous is None or previous.location != given.location):
            runs.append(
                LocationSearchWordsRun(
                    owner_id=owner_id,
                    acceptable_location_id=location_id,
                    location=given.location,
                    status="queued",
                )
            )
        location_entries.append(
            ScreeningRulesLocation(
                acceptable_location_id=location_id,
                position=position,
                location=given.location,
                search_words=words,
            )
        )

    version = ScreeningRulesVersion(
        owner_id=owner_id,
        number=1 if current is None else current.number + 1,
        target_titles=[
            _title_entry(target_title_id, position, given.title, given.focuses)
            for position, (target_title_id, given) in enumerate(zip(title_ids, titles, strict=True))
        ],
        acceptable_locations=location_entries,
    )
    await _add_version(session, version)
    session.add_all(runs)
    if current is not None and _screened_against(version) != _screened_against(current):
        # A posting the earlier rules cleared may not be by these. Even rules put back to what
        # they were screen again: the thresholds may have changed under those between
        await screening_settings.lock_for_change(session, owner_id=owner_id)
        await job_postings.withdraw_screenings(session, owner_id=owner_id)
    return Saved(version=version, runs=runs)


def _screened_against(version: ScreeningRulesVersion) -> object:
    """What Screening reads of the version (see `screening.questions.Rules`): its titles with
    their Focuses, and its locations without their search words."""
    return (
        [
            (title.title, [(focus.centres_on, focus.is_not) for focus in title.focuses])
            for title in version.target_titles
        ],
        [entry.location for entry in version.acceptable_locations],
    )


async def write_search_words_again(
    session: AsyncSession, *, owner_id: uuid.UUID, acceptable_location_id: int
) -> LocationSearchWordsRun:
    """Queue a new run writing the search words of a location in the current Screening
    Rules, which the caller commits and enqueues: once its last run failed, say. Raises
    `NoSuchLocation`, `HasSearchWords`, and `llm_runs.RunUnderWay` while a run for it is
    under way and not stuck."""
    await _lock(session, owner_id)
    current = await current_version(session, owner_id=owner_id)
    entry = None if current is None else _location(current, acceptable_location_id)
    if entry is None:
        raise NoSuchLocation
    if entry.search_words is not None:
        raise HasSearchWords
    latest = (await latest_runs(session, [acceptable_location_id])).get(acceptable_location_id)
    await llm_runs.clear_the_way(session, [] if latest is None else [latest])
    run = LocationSearchWordsRun(
        owner_id=owner_id,
        acceptable_location_id=acceptable_location_id,
        location=entry.location,
        status="queued",
    )
    session.add(run)
    return run


async def current_version(
    session: AsyncSession, *, owner_id: uuid.UUID
) -> ScreeningRulesVersion | None:
    return await session.scalar(
        select(ScreeningRulesVersion)
        .where(ScreeningRulesVersion.owner_id == owner_id)
        .order_by(ScreeningRulesVersion.number.desc())
        .limit(1)
    )


async def current(session: AsyncSession, *, owner_id: uuid.UUID) -> ScreeningRules | None:
    """The current Screening Rules, or None while the user has saved none."""
    version = await current_version(session, owner_id=owner_id)
    return None if version is None else await with_runs(session, version)


async def version(
    session: AsyncSession, *, owner_id: uuid.UUID, version_id: int
) -> ScreeningRules | None:
    found = await session.scalar(
        select(ScreeningRulesVersion).where(
            ScreeningRulesVersion.id == version_id, ScreeningRulesVersion.owner_id == owner_id
        )
    )
    return None if found is None else await with_runs(session, found)


async def with_runs(session: AsyncSession, version: ScreeningRulesVersion) -> ScreeningRules:
    location_ids = [entry.acceptable_location_id for entry in version.acceptable_locations]
    return ScreeningRules(
        version=version,
        runs=await latest_runs(session, location_ids),
        frequencies=await frequencies(session, version),
    )


async def latest_runs(
    session: AsyncSession, location_ids: Iterable[int]
) -> dict[int, LocationSearchWordsRun]:
    """The latest run writing each location's search words, by its id."""
    ids = list(location_ids)
    if not ids:
        return {}
    found = await session.scalars(
        select(LocationSearchWordsRun)
        .where(LocationSearchWordsRun.acceptable_location_id.in_(ids))
        .order_by(LocationSearchWordsRun.acceptable_location_id, LocationSearchWordsRun.id.desc())
        .ext(distinct_on(LocationSearchWordsRun.acceptable_location_id))
    )
    return {run.acceptable_location_id: run for run in found}


async def search_words_wanted(session: AsyncSession, run: LocationSearchWordsRun) -> Refusal | None:
    """Why the run's words are no longer wanted, if they are not: its location was reworded
    or removed, or given search words, since it was queued."""
    current = await current_version(session, owner_id=run.owner_id)
    entry = None if current is None else _location(current, run.acceptable_location_id)
    if entry is None or entry.location != run.location:
        return Refusal(
            "locked", "The location was reworded or removed meanwhile, so its words were dropped"
        )
    if entry.search_words is not None:
        return Refusal(
            "locked", "The location was given search words meanwhile, so these were dropped"
        )
    return None


async def store_search_words(
    session: AsyncSession, run: LocationSearchWordsRun, words: Sequence[str]
) -> Refusal | None:
    """Store the run's words in a new version of the Screening Rules, the rest of it as it
    is now; or why they are no longer wanted, storing nothing."""
    await _lock(session, run.owner_id)
    refusal = await search_words_wanted(session, run)
    if refusal is not None:
        return refusal
    current = await current_version(session, owner_id=run.owner_id)
    assert current is not None  # it holds the location, as just checked
    run.search_words = list(words)
    await _add_version(
        session,
        ScreeningRulesVersion(
            owner_id=run.owner_id,
            number=current.number + 1,
            target_titles=[
                _title_entry(
                    entry.target_title_id,
                    entry.position,
                    entry.title,
                    [Focus(focus.centres_on, focus.is_not) for focus in entry.focuses],
                )
                for entry in current.target_titles
            ],
            acceptable_locations=[
                ScreeningRulesLocation(
                    acceptable_location_id=entry.acceptable_location_id,
                    position=entry.position,
                    location=entry.location,
                    search_words=list(words)
                    if entry.acceptable_location_id == run.acceptable_location_id
                    else entry.search_words,
                )
                for entry in current.acceptable_locations
            ],
        ),
    )
    return None


async def frequencies(
    session: AsyncSession, version: ScreeningRulesVersion
) -> dict[int, Frequency]:
    """How often Discovery searches for each Target Title of the version, by its id: as it
    is set now, since frequencies are not versioned."""
    ids = [title.target_title_id for title in version.target_titles]
    if not ids:
        return {}
    found = await session.execute(
        select(TargetTitle.id, TargetTitle.frequency).where(TargetTitle.id.in_(ids))
    )
    return {target_title_id: frequency for target_title_id, frequency in found}


async def set_frequency(
    session: AsyncSession, *, owner_id: uuid.UUID, target_title_id: int, frequency: Frequency
) -> ScreeningRulesVersion:
    """Set how often Discovery searches for a Target Title of the current Screening Rules,
    and make the Searches again: no new version, so nothing is screened again. Returns the
    current version; the caller commits. Raises `NoSuchTitle`, changing nothing. Unchecked:
    Discovery checks it first against Serper's freshness filter (see `discovery.freshness`)."""
    await _lock(session, owner_id)
    current = await current_version(session, owner_id=owner_id)
    if current is None or all(
        title.target_title_id != target_title_id for title in current.target_titles
    ):
        raise NoSuchTitle
    (await session.get_one(TargetTitle, target_title_id)).frequency = frequency
    await session.flush()
    await _sync_searches(session, current)
    return current


async def _add_version(session: AsyncSession, version: ScreeningRulesVersion) -> None:
    """Add a new version, and make the Searches it makes."""
    session.add(version)
    await _sync_searches(session, version)


async def _sync_searches(session: AsyncSession, version: ScreeningRulesVersion) -> None:
    every = await frequencies(session, version)
    await searches.sync(session, owner_id=version.owner_id, pairings=_pairings(version, every))


def _pairings(
    version: ScreeningRulesVersion, every: dict[int, Frequency]
) -> Iterator[tuple[str, str, Frequency]]:
    """Each Target Title, paired with each search word, in the rules' order, with how often
    the title is searched for."""
    for title in version.target_titles:
        for location in version.acceptable_locations:
            for word in location.search_words or []:
                yield title.title, word, every[title.target_title_id]


def _title_entry(
    target_title_id: int, position: int, title: str, focuses: Iterable[Focus]
) -> ScreeningRulesTitle:
    return ScreeningRulesTitle(
        target_title_id=target_title_id,
        position=position,
        title=title,
        focuses=[
            ScreeningRulesFocus(
                position=focus_position,
                centres_on=focus.centres_on,
                is_not=focus.is_not,
            )
            for focus_position, focus in enumerate(focuses)
        ],
    )


def _location(
    version: ScreeningRulesVersion, acceptable_location_id: int
) -> ScreeningRulesLocation | None:
    return next(
        (
            entry
            for entry in version.acceptable_locations
            if entry.acceptable_location_id == acceptable_location_id
        ),
        None,
    )


def _search_words(
    previous: ScreeningRulesLocation | None, given: LocationToSave
) -> list[str] | None:
    """A location's search words as saved: the ones given; without them, the ones stored
    while it reads the same; else none yet, for the LLM to write."""
    if given.search_words is not None:
        return list(given.search_words)
    if previous is not None and previous.location == given.location:
        return previous.search_words
    return None


def _check_ids(kind: str, given: list[int | None], current: AbstractSet[int]) -> None:
    named = [found for found in given if found is not None]
    if len(set(named)) != len(named):
        raise NotInRules(f"A {kind} is given twice")
    unknown = set(named) - current
    if unknown:
        raise NotInRules(f"No {kind} {min(unknown)} in the current Screening Rules")


async def _new_id(session: AsyncSession, identity: TargetTitle | AcceptableLocation) -> int:
    session.add(identity)
    await session.flush()  # assigns its id
    return identity.id


async def _lock(session: AsyncSession, owner_id: uuid.UUID) -> None:
    """Lock the owner's Screening Rules until the transaction ends, so saves (and stored
    search words) read the current version and number the next one at a time. An advisory
    lock, since there is no row to lock before the first version."""
    key = func.hashtextextended(f"user-input:{owner_id}:screening-rules", 0)
    await session.execute(select(func.pg_advisory_xact_lock(key)))
