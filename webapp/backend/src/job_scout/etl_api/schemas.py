import base64
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AwareDatetime,
    Base64Bytes,
    BaseModel,
    BeforeValidator,
    Field,
    model_validator,
)

from job_scout.discovery import caps, runs
from job_scout.discovery import domain as discovery
from job_scout.discovery.models import RunKind
from job_scout.etl_api import domain as etl_api
from job_scout.fields import NonBlank
from job_scout.job_postings.domain import PulledPosting
from job_scout.job_postings.extraction import WorkplaceType
from job_scout.search_providers.models import (
    FRESH_RUN_PROVIDERS,
    Freshness,
    SearchProvider,
    SearchProviderKey,
)
from job_scout.watchlist.models import WatchlistEntry


class AdapterReport(BaseModel):
    adapters: list[str]  # the ATSs whose Pipelines the ETL runs, by registry name


class SupportedAts(BaseModel):
    supported: list[str]  # the supported ATSs, by name, in order


class EtlWatchlistEntry(BaseModel):
    ats: str
    ats_board: str
    verified: bool
    company_name: str

    @classmethod
    def of(cls, entry: WatchlistEntry) -> "EtlWatchlistEntry":
        return cls(
            ats=entry.ats,
            ats_board=entry.ats_board,
            verified=entry.verified,
            company_name=entry.company_name,
        )


def _without_nul(value: Any) -> Any:
    """The JSON value with NUL characters dropped from its texts: Postgres stores none, and
    one in a posting must not keep its whole board out."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, list):
        return [_without_nul(item) for item in value]
    if isinstance(value, dict):
        return {_without_nul(key): _without_nul(item) for key, item in value.items()}
    return value


# Before any other check, so a text of nothing else is blank
_Stored = BeforeValidator(_without_nul)

# What identifies something: never altered to fit, so refused with a NUL in it
_Identifier = Annotated[NonBlank, Field(pattern=r"^[^\x00]*$")]

# Names one pull of one board: made by the ETL, and the same on every retry of it, so that a
# pull reported twice counts once
PullId = Annotated[_Identifier, Field(examples=["4b0a7c8e-7f0e-4d0c-9a55-0f5f6c1d2e3a"])]


class SnapshotPosting(BaseModel):
    """One posting on the board, as the ETL's adapter mapped it."""

    ats_posting_id: _Identifier  # the ATS's own id, unique on the board
    title: Annotated[NonBlank, _Stored]
    location_text: Annotated[str | None, _Stored] = None
    workplace_type: WorkplaceType | None = None  # only what the ATS itself says
    # The complete plain text; null only in a snapshot without descriptions
    description: Annotated[str | None, _Stored] = None
    url: Annotated[str | None, _Stored] = None
    ats_published_at: AwareDatetime | None = None
    raw_payload: Annotated[dict[str, Any], _Stored]  # the posting as the ATS sent it


class BoardSnapshot(BaseModel):
    """Everything one pull read from a board."""

    pull_id: PullId
    ats: _Identifier
    ats_board: _Identifier
    complete: bool  # whether these are all the board's postings: only then may others close
    includes_descriptions: bool
    board_name: Annotated[str | None, _Stored] = None  # the company, as the ATS names it
    postings: list[SnapshotPosting]

    @model_validator(mode="after")
    def _described(self) -> Self:
        if not self.includes_descriptions:
            raise ValueError("snapshots without descriptions are not ingested yet")
        missing = [p.ats_posting_id for p in self.postings if p.description is None]
        if missing:
            raise ValueError(
                f"includes_descriptions is true, but {len(missing)} postings have none, "
                f"such as {missing[0]}"
            )
        return self

    def pulled(self) -> list[PulledPosting]:
        return [
            PulledPosting(
                ats_posting_id=posting.ats_posting_id,
                title=posting.title,
                location_text=(posting.location_text or "").strip() or None,
                workplace_type=posting.workplace_type,
                description=posting.description or "",
                url=posting.url,
                ats_published_at=posting.ats_published_at,
                raw_payload=posting.raw_payload,
            )
            for posting in self.postings
        ]


class SnapshotIngested(BaseModel):
    """What a snapshot came to: all zeros for a retry of one already stored, and for the board
    of a company Discovery rejected, or could not check yet."""

    board: Literal["ingested", "rejected", "undecided"]
    new: int
    changed: int  # already stored, with another title, location or description
    unchanged: int
    reopened: int  # closed ones on the board again, counted as changed or unchanged too
    closed: int  # open ones no longer on the board

    @classmethod
    def of(cls, ingested: etl_api.Ingested) -> "SnapshotIngested":
        stored = ingested.stored
        return cls(
            board=ingested.board,
            new=stored.new,
            changed=stored.changed,
            unchanged=stored.unchanged,
            reopened=stored.reopened,
            closed=ingested.closed,
        )


class LogoDue(BaseModel):
    """A board on whose page a company's logo is to be looked for."""

    ats: str
    ats_board: str

    @classmethod
    def of(cls, entry: WatchlistEntry) -> "LogoDue":
        return cls(ats=entry.ats, ats_board=entry.ats_board)


def _strictly_base64(value: Any) -> Any:
    """Refuse text that is not Base64, which `Base64Bytes` reads as the bytes it can find."""
    if isinstance(value, str):
        base64.b64decode(value, validate=True)
    return value


class LogoCheck(BaseModel):
    """What looking for a company's logo on its board page found."""

    ats: _Identifier
    ats_board: _Identifier
    # As the page gave it, in Base64; null when it shows none
    image: Annotated[Base64Bytes | None, BeforeValidator(_strictly_base64)]


class LogoChecked(BaseModel):
    kept: bool  # whether the company has a logo now: not when the image cannot be kept


class PullOutcome(BaseModel):
    """A pull that produced no snapshot."""

    pull_id: PullId
    ats: _Identifier
    ats_board: _Identifier
    outcome: Literal["failed", "rate_limited"]
    error: Annotated[NonBlank, _Stored] = Field(examples=["Greenhouse answered 404 Not Found"])


class EtlSearchRun(BaseModel):
    """A Search Run that is due: one Search, on one search host, through one Search
    Provider."""

    # Made by the webapp as it hands the run out: the ETL reports the run under it, on every
    # retry, and only that report lets go of what the run holds of the Monthly Cap
    run_id: str = Field(examples=["0d9c1f5e-3b7a-4c52-8f0e-6a2b9d4c7e11"])
    search_id: int
    target_title: str
    location_word: str
    host: str
    provider: SearchProvider
    kind: RunKind  # a Fresh Run, or a Full Sweep
    # How old a page to ask for at most, as Serper's `tbs=qdr:` filter sets it: none for a
    # Full Sweep, or a Fresh Run with no filter
    freshness: Freshness
    max_pages: int  # the most pages of results to read
    # The most requests to make, retries included: what the run holds of the Search
    # Provider's Monthly Cap until it is reported
    max_requests: int

    @classmethod
    def of(cls, handed: caps.HandedOut) -> "EtlSearchRun":
        run = handed.run
        return cls(
            run_id=handed.run_id,
            search_id=run.search.id,
            target_title=run.search.target_title,
            location_word=run.search.location_word,
            host=run.host,
            provider=run.search_provider,
            kind=run.kind,
            freshness=run.freshness,
            max_pages=run.max_pages,
            max_requests=handed.max_requests,
        )


class EtlSearchProvider(BaseModel):
    """A Search Provider in use. The one place its key leaves the backend in full (ADR 0006):
    the ETL makes the searches."""

    provider: SearchProvider
    api_key: str

    @classmethod
    def of(cls, key: SearchProviderKey) -> "EtlSearchProvider":
        return cls(provider=key.search_provider, api_key=key.api_key)


class DueAsk(BaseModel):
    """Discovery's ask for what is due."""

    # Made by the ETL, one per Discovery run and the same on every ask of it, retries
    # included: an ask under it again hands out what it holds and did not report under the
    # same run ids
    batch_id: _Identifier = Field(examples=["5b2e7c1a-9d40-4f8e-a6c3-1e7f0b9d2a54"])


class EtlSearches(BaseModel):
    """What Discovery is to run now: the Search Providers in use, with their keys, and the
    Search Runs that are due and fit in what is left of their Search Provider's Monthly
    Cap."""

    search_providers: list[EtlSearchProvider]  # Serper first; empty while none is in use
    search_runs: list[EtlSearchRun]  # by Search, then Search Provider, then host

    @classmethod
    def of(cls, plan: caps.Handout) -> "EtlSearches":
        return cls(
            search_providers=[EtlSearchProvider.of(key) for key in plan.keys],
            search_runs=[EtlSearchRun.of(run) for run in plan.runs],
        )


# Names one Search Run: the one it was handed out under, and the same on every retry of its
# report, so that a run reported twice counts once
RunId = Annotated[_Identifier, Field(examples=["0d9c1f5e-3b7a-4c52-8f0e-6a2b9d4c7e11"])]


class SearchRunReport(BaseModel):
    """A Search Run: one Search, on one search host, through one Search Provider."""

    run_id: RunId
    search_id: int
    host: _Identifier = Field(examples=["job-boards.greenhouse.io"])
    provider: SearchProvider
    kind: RunKind  # a Fresh Run, or a Full Sweep
    freshness: Freshness = "none"  # the filter it ran with: none for a Full Sweep
    requests: Annotated[int, Field(ge=0)]  # those the provider answered, retries included
    pages: Annotated[int, Field(ge=0)]  # of results it read, before it failed for a failure

    @model_validator(mode="after")
    def _a_kind_it_runs(self) -> Self:
        if self.kind == "full" and self.freshness != "none":
            raise ValueError("a Full Sweep runs with no freshness filter")
        if self.kind == "fresh" and self.provider not in FRESH_RUN_PROVIDERS:
            raise ValueError(f"every run on {self.provider} is a Full Sweep")
        return self

    def reported(self) -> runs.Reported:
        return runs.Reported(
            run_id=self.run_id,
            search_id=self.search_id,
            host=self.host,
            search_provider=self.provider,
            kind=self.kind,
            freshness=self.freshness,
            requests=self.requests,
            pages=self.pages,
        )


class SearchFailure(SearchRunReport):
    """A Search Run that failed, and why."""

    error: Annotated[NonBlank, _Stored] = Field(examples=["Serper answered 429 Too Many Requests"])


class SearchResult(BaseModel):
    url: NonBlank
    # The provider's title for it: Serper gives one; Brave none, and one sent is ignored
    title: str | None = None


class SearchResults(SearchRunReport):
    """A Search Run's raw results, in the provider's ranking order."""

    results: Annotated[list[SearchResult], Field(max_length=10_000)]

    def to_file(self) -> list[discovery.Result]:
        return [discovery.Result(url=result.url, title=result.title) for result in self.results]


class SearchResultsFiled(BaseModel):
    """What the results came to: all zeros for a retry of results already filed."""

    companies_added: int  # new Watchlist entries
    companies_over_limit: int  # supported boards the day's limit left for a later run
    leads: int  # postings on unsupported ATSs, recorded as Leads, new or not
    dropped: int  # on no known ATS, or a bare board on an unsupported one

    @classmethod
    def of(cls, filed: discovery.Filed) -> "SearchResultsFiled":
        return cls(
            companies_added=filed.companies_added,
            companies_over_limit=filed.companies_over_limit,
            leads=filed.leads,
            dropped=filed.dropped,
        )
