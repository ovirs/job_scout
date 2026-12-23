"""Which ATS a URL is on, which ATSs are supported, and how often each is searched.

A URL is recognised from the registry (`registry.py`). An ATS is supported iff the ETL's
latest adapter report names it; before the first report none is. Each ATS has a frequency,
which the owner may set: a supported one is searched every 3 days unless they say, and any
other not at all until they turn it on, when what Discovery finds there becomes Leads. An ATS
with several search hosts (Greenhouse) has one frequency for all of them.
"""

import re
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import unquote, urlsplit

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout.ats_registry.models import AdapterReport, AtsFrequency
from job_scout.ats_registry.registry import BY_NAME, KNOWN_ATS, REGIONAL_HOSTS, UUID, KnownAts
from job_scout.frequencies import Frequency

# How often Discovery searches a supported ATS, unless the owner says
SUPPORTED_FREQUENCY: Frequency = "every_3_days"


@dataclass(frozen=True)
class Board:
    """A board on a known ATS, as a URL names it: by itself or through one of its postings."""

    ats: KnownAts
    ats_board: str
    company_slug: str  # the part of the board that names the company
    posting_id: str | None = None  # the posting's id on the board, when the URL names one

    @property
    def company_key(self) -> str:
        """The company slug as its ATS tells companies apart: lowercased where boards are
        case-insensitive."""
        return self.company_slug.lower() if self.ats.lowercase_board else self.company_slug


@dataclass(frozen=True)
class RegionalBoard:
    """A board on a regional host of a known ATS that the app does not support yet."""

    ats: KnownAts
    host: str


def parse(url: str) -> Board | RegionalBoard | None:
    """The board a URL names, and the posting when it names one, or None when it is on no
    known ATS. A URL may leave out its scheme."""
    text = url.strip()
    if "://" not in text:
        text = "https://" + text
    try:
        parts = urlsplit(text)
    except ValueError:
        return None
    if parts.scheme not in ("http", "https"):
        return None
    host = (parts.hostname or "").removeprefix("www.")
    if host in REGIONAL_HOSTS:
        return RegionalBoard(BY_NAME[REGIONAL_HOSTS[host]], host)
    reduced = host + parts.path.rstrip("/") + (f"?{parts.query}" if parts.query else "")
    for ats in KNOWN_ATS:
        for shape in ats.board_urls:
            match = shape.pattern.fullmatch(reduced)
            if match is None:
                continue
            groups = match.groupdict()
            if groups.get("board") is not None:
                # As the ATS names the board, so one board has one `ats_board` however its
                # URL wrote it: `solo%20funds` is `solo funds`. Whatever builds a URL from
                # it encodes it again
                groups["board"] = unquote(groups["board"])
            board = shape.board.format(**groups)
            return Board(
                ats=ats,
                ats_board=board.lower() if ats.lowercase_board else board,
                company_slug=shape.company.format(**groups),
                posting_id=_posting_id(groups.get("posting")),
            )
    return None


def _posting_id(posting: str | None) -> str | None:
    """A posting's id as one posting always has it: a UUID in lowercase, whatever case the
    URL wrote it in."""
    if posting is not None and UUID.fullmatch(posting):
        return posting.lower()
    return posting


# Words a board's slug often carries besides the company's name
_NOT_THE_NAME = {"career", "careers", "job", "jobs", "uscareers", "external"}


def company_name(slug: str) -> str:
    """A readable company name from a board's slug: `acme-corp` reads `Acme Corp`. A word
    already written with capitals keeps them."""
    words = [word for word in re.split(r"[-_.\s]+", slug) if word]
    while len(words) > 1 and words[0].lower() in _NOT_THE_NAME:
        words.pop(0)
    while len(words) > 1 and words[-1].lower() in _NOT_THE_NAME:
        words.pop()
    return " ".join(word if word != word.lower() else word.capitalize() for word in words)


class UnknownAts(Exception):
    def __init__(self, names: list[str]) -> None:
        super().__init__(f"Not a known ATS: {', '.join(names)}")
        self.names = names


class UnknownSearchHost(Exception):
    def __init__(self, host: str) -> None:
        super().__init__(f"Not a known ATS's search host: {host}")


def on_search_host(host: str) -> KnownAts:
    """The ATS Discovery searches on `host`. Raises `UnknownSearchHost`."""
    for ats in KNOWN_ATS:
        if host in ats.search_hosts:
            return ats
    raise UnknownSearchHost(host)


async def record_report(session: AsyncSession, adapters: list[str]) -> frozenset[str]:
    """Replace the supported ATSs with those the report names, and return them; the caller
    commits. Refused, changing nothing, when it names an ATS the registry does not know."""
    unknown = sorted({name for name in adapters if name not in BY_NAME})
    if unknown:
        raise UnknownAts(unknown)
    supported = sorted(set(adapters))
    report = {"adapters": supported, "reported_at": datetime.now(UTC)}
    await session.execute(
        insert(AdapterReport)
        .values(id=1, **report)
        .on_conflict_do_update(index_elements=[AdapterReport.id], set_=report)
    )
    return frozenset(supported)


async def supported(session: AsyncSession) -> frozenset[str] | None:
    """The names of the supported ATSs, or None before the ETL first reported its adapters."""
    adapters = await session.scalar(select(AdapterReport.adapters))
    return None if adapters is None else frozenset(adapters)


@dataclass(frozen=True)
class AtsSearched:
    """A known ATS, whether it is supported, and how often Discovery searches it."""

    ats: KnownAts
    supported: bool
    frequency: Frequency


async def frequencies(session: AsyncSession, *, owner_id: uuid.UUID) -> list[AtsSearched]:
    """Every known ATS, in the registry's order, with how often Discovery searches it: as the
    owner set it, else every 3 days while it is supported and never while it is not."""
    names = await supported(session) or frozenset()
    rows = await session.execute(
        select(AtsFrequency.ats, AtsFrequency.frequency).where(AtsFrequency.owner_id == owner_id)
    )
    chosen = {name: frequency for name, frequency in rows}
    return [
        AtsSearched(
            ats=ats,
            supported=ats.name in names,
            frequency=chosen.get(ats.name, SUPPORTED_FREQUENCY if ats.name in names else "off"),
        )
        for ats in KNOWN_ATS
    ]


async def searched(session: AsyncSession, *, owner_id: uuid.UUID) -> list[AtsSearched]:
    """The ATSs Discovery searches, in the registry's order: those whose frequency is not
    off."""
    return [
        each for each in await frequencies(session, owner_id=owner_id) if each.frequency != "off"
    ]


async def save_frequency(
    session: AsyncSession, *, owner_id: uuid.UUID, ats: str, frequency: Frequency
) -> AtsSearched:
    """Set how often Discovery searches the ATS, from its next run; the caller commits.
    Raises `UnknownAts`, changing nothing."""
    if ats not in BY_NAME:
        raise UnknownAts([ats])
    await session.execute(
        insert(AtsFrequency)
        .values(owner_id=owner_id, ats=ats, frequency=frequency)
        .on_conflict_do_update(
            index_elements=[AtsFrequency.owner_id, AtsFrequency.ats],
            set_={"frequency": frequency},
        )
    )
    names = await supported(session) or frozenset()
    return AtsSearched(ats=BY_NAME[ats], supported=ats in names, frequency=frequency)
