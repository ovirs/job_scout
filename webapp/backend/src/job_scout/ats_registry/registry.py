"""The known ATSs: every applicant tracking system the app recognises in a URL.

One declarative list, with no "supported" flag: an ATS is supported only while the ETL's
latest adapter report names it (see `domain.py`). To add an ATS, add a `KnownAts` below with
the hosts Discovery searches and the URL shapes that name one of its boards; the README
walks through it.
"""

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class BoardUrl:
    """One shape of URL that names a board: `pattern` is matched in full against the URL
    reduced to `host/path` (lowercased host, no `www.`, no trailing slash), with the query
    string appended as `?query` when there is one. `board` is formatted from its named
    groups into the board's identity on its ATS, `ats_board`; `company` into the slug its
    company name is tidied from."""

    pattern: re.Pattern[str]
    board: str
    company: str  # formatted the same way: the part of the board that names the company


@dataclass(frozen=True)
class KnownAts:
    name: str  # as the ETL's adapters report it, and as stored on Job Postings
    label: str  # as the user reads it
    search_hosts: tuple[str, ...]  # the `site:` hosts Discovery searches
    board_urls: tuple[BoardUrl, ...]
    lowercase_board: bool = False  # boards are case-insensitive on this ATS


def _url(pattern: str, board: str = "{board}", company: str = "{board}") -> BoardUrl:
    return BoardUrl(re.compile(pattern), board, company)


# A board's slug, as one path segment
_SLUG = r"(?P<board>[A-Za-z0-9][A-Za-z0-9_.-]*)"
# Anything after the board's own path: a posting, an application form, a filter
_REST = r"(?:/[^?]*)?(?:\?.*)?"
# A locale in a path, which is never a board: `en` or `en-US` on Workday; always with its
# region, such as `en-US`, on Rippling, whose two-letter board slugs (`hp`) are real
_LOCALE = r"[a-z]{2}(?:-[A-Za-z]{2})?"
_NOT_A_LOCALE = r"(?!" + _LOCALE + r"(?:/|$))"
_REGIONAL_LOCALE = r"[a-z]{2}-[A-Za-z]{2}"
_NOT_A_REGIONAL_LOCALE = r"(?!" + _REGIONAL_LOCALE + r"(?:/|$))"
# A host label
_LABEL = r"[a-z0-9][a-z0-9-]*"


KNOWN_ATS: tuple[KnownAts, ...] = (
    KnownAts(
        name="greenhouse",
        label="Greenhouse",
        search_hosts=("job-boards.greenhouse.io", "boards.greenhouse.io"),
        board_urls=(
            # Embedded boards and postings name the board in `for=`
            _url(
                r"(?:job-boards|boards)\.greenhouse\.io/embed/[a-z_/]+\?(?:.*&)?for="
                r"(?P<board>[A-Za-z0-9_-]+)(?:&.*)?"
            ),
            _url(r"(?:job-boards|boards)\.greenhouse\.io/(?!embed(?:/|$))" + _SLUG + _REST),
        ),
        lowercase_board=True,
    ),
    KnownAts(
        name="ashby",
        label="Ashby",
        search_hosts=("jobs.ashbyhq.com",),
        board_urls=(_url(r"jobs\.ashbyhq\.com/" + _SLUG + _REST),),
    ),
    KnownAts(
        name="lever",
        label="Lever",
        search_hosts=("jobs.lever.co",),
        board_urls=(_url(r"jobs\.lever\.co/" + _SLUG + _REST),),
        lowercase_board=True,
    ),
    KnownAts(
        name="workday",
        label="Workday",
        search_hosts=("myworkdayjobs.com",),
        board_urls=(
            # `{tenant}.{cluster}.myworkdayjobs.com/[{locale}/]{site}`: the board is the
            # host and the site, without the locale, the site's case kept
            _url(
                r"(?P<host>(?P<tenant>" + _LABEL + r")\.wd\d+\.myworkdayjobs\.com)"
                r"/(?:"
                + _LOCALE
                + r"/)?"
                + _NOT_A_LOCALE
                + r"(?P<site>(?!(?:job|wday)(?:/|$))[A-Za-z0-9_-]+)"
                + _REST,
                board="{host}/{site}",
                company="{tenant}",
            ),
        ),
    ),
    KnownAts(
        name="icims",
        label="iCIMS",
        search_hosts=("icims.com",),
        board_urls=(_url(r"(?P<board>" + _LABEL + r")\.icims\.com" + _REST),),
        lowercase_board=True,
    ),
    KnownAts(
        name="workable",
        label="Workable",
        search_hosts=("apply.workable.com",),
        board_urls=(_url(r"apply\.workable\.com/(?!j(?:/|$))" + _SLUG + _REST),),
        lowercase_board=True,
    ),
    KnownAts(
        name="rippling",
        label="Rippling",
        search_hosts=("ats.rippling.com",),
        board_urls=(
            _url(
                r"ats\.rippling\.com/(?:"
                + _REGIONAL_LOCALE
                + r"/)?"
                + _NOT_A_REGIONAL_LOCALE
                + _SLUG
                + _REST
            ),
        ),
    ),
    KnownAts(
        name="smartrecruiters",
        label="SmartRecruiters",
        search_hosts=("jobs.smartrecruiters.com",),
        board_urls=(_url(r"jobs\.smartrecruiters\.com/(?!oneclick-ui(?:/|$))" + _SLUG + _REST),),
    ),
)

# Hosts recognised only to say that their boards are not supported yet: the EU instances of
# Greenhouse and Lever, which are neither searched nor pulled
REGIONAL_HOSTS: dict[str, str] = {
    "job-boards.eu.greenhouse.io": "greenhouse",
    "boards.eu.greenhouse.io": "greenhouse",
    "jobs.eu.lever.co": "lever",
}

BY_NAME: dict[str, KnownAts] = {ats.name: ats for ats in KNOWN_ATS}

# Every host Discovery searches, in the registry's order
SEARCH_HOSTS: tuple[str, ...] = tuple(host for ats in KNOWN_ATS for host in ats.search_hosts)
