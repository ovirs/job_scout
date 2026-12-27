"""Tuning Screening: what a change of its thresholds would do to the open Pipeline postings,
for free, from their stored scores; saving the change; and switching the screening model.

Scores are judged afresh by the thresholds on screen only while they are up to date (see
`domain.up_to_date`): of the posting's current text, against the current Screening Rules, by
the screening model. The others wait to be screened anyway, by the thresholds saved then.

A posting that would newly pass title and location, whose Target Title has Focuses never asked
about it, cannot screen in before a Focus check, which costs a Decisions call. So a save that
calls for new ones is refused unless each of them is among those the user confirmed, as the
preview named them; what the user is asked again about is then what the refused save found.
Once saved, the posting is due its check (`JobPosting.focus_check_due`), which the look for
postings to screen queues as any other automatic work. Every other posting is judged there and
then, and those that newly screen in go on to their extraction and Evaluation.

Closed postings count in no preview, but a save judges their scores too, so that one that
reopens with its text unchanged stands by the thresholds in force; a Focus check it needs is
made then, as for any posting that arrives.

Switching the model puts its thresholds back to those shipped with it, and makes every
Pipeline posting's Screening out of date: none is cleared for extraction or Evaluation by
the earlier model's scores, though they stay shown until it is screened again.

Changing the Discovery thresholds alone does nothing more: they are for the boards checked
from then on.
"""

import uuid
from collections.abc import Set
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from decimal import Decimal

import procrastinate
from sqlalchemy import ColumnElement, String, and_, cast, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from job_scout import queue
from job_scout.job_postings import domain as job_postings
from job_scout.job_postings.models import JobPosting
from job_scout.llm.decisions import about_tokens
from job_scout.llm.interface import Usage
from job_scout.model_prices import domain as model_prices
from job_scout.screening.domain import rules_of, screenable, up_to_date
from job_scout.screening.models import ScreeningRun
from job_scout.screening.questions import (
    Posting,
    Rules,
    ScreeningScores,
    Verdict,
    focus_request,
    judge,
)
from job_scout.screening_rules import domain as screening_rules
from job_scout.settings import domain as provider_settings
from job_scout.settings import screening as screening_settings
from job_scout.settings.domain import SCREENING_PROVIDER
from job_scout.settings.screening import (
    MODELS,
    DiscoveryThresholds,
    PostingThresholds,
    ScreeningSettings,
)


class UnknownModel(Exception):
    """The app ships no thresholds for the model, so it cannot screen with it."""


class ModelSwitched(Exception):
    """The thresholds are for another model than the one that screens now."""


class ChecksNotConfirmed(Exception):
    """Saving the thresholds would start Focus checks the user has not confirmed."""

    def __init__(self, count: int) -> None:
        super().__init__(count)
        self.count = count


@dataclass(frozen=True)
class Judged:
    """A posting whose scores are up to date, as it is and as the thresholds given make it."""

    id: int
    open: bool
    # As stored: whether it screened in, and whether it waits for a Focus check already
    screened_in: bool
    focus_check_due: bool
    newly_passes: bool  # passes title and location by the thresholds given, not the saved ones
    verdict: Verdict
    focus_check_size: int  # what asking its Focuses sends, in characters; 0 with none to ask

    @property
    def newly_due(self) -> bool:
        """Whether it needs a Focus check it does not wait for yet."""
        return self.verdict == "needs_focus_check" and not self.focus_check_due


@dataclass(frozen=True)
class Preview:
    """What saving the thresholds would do to the owner's open Pipeline postings."""

    model: str
    newly_pass: int  # pass title and location, and do not by the saved thresholds
    screen_in: int  # screen in at once, on the scores they have
    screen_out: int  # screened in until now
    focus_checks: list[int]  # the postings that need a Focus check first
    focus_checks_waiting: int  # those that wait for one already, and still would
    # Newly pass, but have no description to check a Focus against until it is fetched
    need_description: int
    to_screen: int  # to be screened anyway, by the thresholds saved then: counted in no other
    # Whether the Google key is on Google's paid tier, and about what the Focus checks would
    # cost there, in dollars: nothing on the free one; else None while the model has no price
    google_paid_tier: bool
    focus_checks_cost: Decimal | None


async def preview(
    session: AsyncSession, *, owner_id: uuid.UUID, thresholds: PostingThresholds
) -> Preview:
    """What saving these thresholds would do. Reads only: it calls and queues nothing."""
    settings = await screening_settings.read(session, owner_id=owner_id)
    judged = await _judged(session, owner_id, settings, thresholds, screenable(owner_id))
    every = await session.scalar(
        select(func.count()).select_from(JobPosting).where(screenable(owner_id))
    )
    checks = [each for each in judged if each.newly_due]
    paid_tier = await provider_settings.on_paid_tier(session, owner_id=owner_id)
    return Preview(
        model=settings.model,
        newly_pass=sum(each.newly_passes for each in judged),
        screen_in=sum(each.verdict == "in" and not each.screened_in for each in judged),
        screen_out=sum(each.verdict != "in" and each.screened_in for each in judged),
        focus_checks=[each.id for each in checks],
        focus_checks_waiting=sum(
            each.verdict == "needs_focus_check" and each.focus_check_due for each in judged
        ),
        need_description=sum(
            each.verdict == "needs_description" and each.newly_passes for each in judged
        ),
        to_screen=(every or 0) - len(judged),
        google_paid_tier=paid_tier,
        focus_checks_cost=(
            await _cost(session, owner_id, settings.model, checks) if paid_tier else Decimal(0)
        ),
    )


async def _judged(
    session: AsyncSession,
    owner_id: uuid.UUID,
    settings: ScreeningSettings,
    thresholds: PostingThresholds,
    among: ColumnElement[bool],
    *,
    lock: bool = False,
) -> list[Judged]:
    """The owner's postings `among` those given whose scores are up to date, judged by the
    thresholds given; with `lock`, locked until the transaction ends, in the order of their
    ids, as every operation that locks several takes them. Their descriptions, which are
    large, are not loaded."""
    version = await screening_rules.current_version(session, owner_id=owner_id)
    if version is None:
        return []
    rules = rules_of(version)
    query = (
        select(
            JobPosting.id,
            JobPosting.title,
            JobPosting.closed_at.is_(None),
            JobPosting.screened_in.is_(True),
            JobPosting.focus_check_due,
            JobPosting.screening_scores,
            # As it is sent: quoted, with its line breaks and quotes escaped
            func.length(cast(func.to_json(JobPosting.description), String)) - 2,
        )
        .where(among, up_to_date(rules.hash(), settings.model))
        .order_by(JobPosting.id)
    )
    rows = await session.execute(query.with_for_update() if lock else query)
    found = []
    for id_, title, open_, screened_in, focus_check_due, stored, description_length in rows:
        scores = ScreeningScores.model_validate(stored)
        verdict = judge(rules, scores, thresholds, has_description=description_length > 0)
        size = (
            _focus_check_size(rules, scores, title) + description_length
            if verdict == "needs_focus_check"
            else 0
        )
        found.append(
            Judged(
                id=id_,
                open=open_,
                screened_in=screened_in,
                focus_check_due=focus_check_due,
                newly_passes=scores.passes_title_and_location(thresholds)
                and not scores.passes_title_and_location(settings.posting),
                verdict=verdict,
                focus_check_size=size,
            )
        )
    return found


def _focus_check_size(rules: Rules, scores: ScreeningScores, title: str) -> int:
    """What the posting's Focus request sends besides its description, in characters."""
    without_description = Posting(title=title, location_text=None, description="")
    focuses = rules.focuses_of(scores.matched_target_title())
    return focus_request(without_description, focuses).size()


async def _cost(
    session: AsyncSession, owner_id: uuid.UUID, model: str, checks: list[Judged]
) -> Decimal | None:
    """About what the checks would cost on Google's paid tier: the tokens of what each sends,
    about four characters each, at the model's price now. A Decisions model's answers are free;
    a retry, which would cost again, is not foreseen."""
    prices = await model_prices.read(session, owner_id=owner_id)
    price = prices.at(SCREENING_PROVIDER, model, datetime.now(UTC))
    if price is None:
        return None
    tokens = sum(about_tokens(each.focus_check_size) for each in checks)
    return price.cost(
        Usage(input_tokens=tokens, cache_read_tokens=0, cache_write_tokens=None, output_tokens=0)
    )


async def save_posting_thresholds(
    session: AsyncSession,
    task_queue: procrastinate.App,
    *,
    owner_id: uuid.UUID,
    model: str,
    thresholds: PostingThresholds,
    confirmed: Set[int],
) -> None:
    """Make these the owner's posting thresholds for the model, and judge every posting by
    them, committed; then look at once for the Focus checks and the extractions that are due.
    Raises `ModelSwitched` when the model is no longer the one that screens, and
    `ChecksNotConfirmed` when an open posting would need a new Focus check and is not among
    those `confirmed`, either saving nothing."""
    await screening_settings.lock_for_change(session, owner_id=owner_id)
    settings = await _settings_for(session, owner_id, model)
    if thresholds == settings.posting:
        return
    judged = await _judged(session, owner_id, settings, thresholds, _pulled(owner_id), lock=True)
    unconfirmed = [
        each for each in judged if each.open and each.newly_due and each.id not in confirmed
    ]
    if unconfirmed:
        raise ChecksNotConfirmed(len(unconfirmed))
    await screening_settings.save(session, replace(settings, posting=thresholds), owner_id=owner_id)
    changed = []
    for each in judged:
        now = (each.verdict == "in", each.verdict == "needs_focus_check")
        if now != (each.screened_in, each.focus_check_due):
            changed.append({"id": each.id, "screened_in": now[0], "focus_check_due": now[1]})
    if changed:
        await session.execute(update(JobPosting), changed)
    due = [each.id for each in judged if each.newly_due]
    if due:
        # Confirmed now, each is made even if an earlier one, for the same request, failed
        await session.execute(
            update(ScreeningRun)
            .where(ScreeningRun.job_posting_id.in_(due), ScreeningRun.status == "failed")
            .values(screening_version=None)
            .execution_options(synchronize_session=False)
        )
    await session.commit()
    if any(each["focus_check_due"] for each in changed):
        await queue.screen_soon(task_queue)
    if any(each["screened_in"] for each in changed):
        await queue.look_soon(task_queue, queue.PIPELINE_WORK_TASK)


async def save_discovery_thresholds(
    session: AsyncSession, *, owner_id: uuid.UUID, model: str, thresholds: DiscoveryThresholds
) -> None:
    """Make these the owner's thresholds for the boards Discovery finds from now on,
    committed. Raises `ModelSwitched` when the model is no longer the one in use."""
    await screening_settings.lock_for_change(session, owner_id=owner_id)
    settings = await _settings_for(session, owner_id, model)
    await screening_settings.save(
        session, replace(settings, discovery=thresholds), owner_id=owner_id
    )
    await session.commit()


async def _settings_for(
    session: AsyncSession, owner_id: uuid.UUID, model: str
) -> ScreeningSettings:
    settings = await screening_settings.read(session, owner_id=owner_id)
    if settings.model != model:
        raise ModelSwitched
    return settings


async def switch_model(
    session: AsyncSession, task_queue: procrastinate.App, *, owner_id: uuid.UUID, model: str
) -> None:
    """Screen with the model from now on, by its shipped thresholds, committed, and look at
    once for the postings to screen again: every open Pipeline posting. The model in use
    already keeps its thresholds and what it screened. Raises `UnknownModel`."""
    if model not in MODELS:
        raise UnknownModel
    await screening_settings.lock_for_change(session, owner_id=owner_id)
    if (await screening_settings.read(session, owner_id=owner_id)).model == model:
        return
    await screening_settings.save(session, MODELS[model], owner_id=owner_id)
    await job_postings.withdraw_screenings(session, owner_id=owner_id)
    await session.commit()
    await queue.screen_soon(task_queue)


def _pulled(owner_id: uuid.UUID) -> ColumnElement[bool]:
    """The owner's Pipeline postings, open or closed."""
    return and_(JobPosting.owner_id == owner_id, JobPosting.ats.is_not(None))
