from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, HTTPException

from job_scout.job_postings.routes import job_posting_or_404
from job_scout.routing import Owner, Session, TaskQueue
from job_scout.screening import domain as screening
from job_scout.screening import tuning
from job_scout.screening.schemas import (
    DiscoveryThresholdsSave,
    PostingThresholdsBody,
    PostingThresholdsSave,
    ScreeningModelSave,
    ScreeningRead,
    ScreeningRunRead,
    ThresholdsPreviewRead,
)

router = APIRouter(prefix="/api")


@router.get("/screening")
async def get_screening(session: Session, owner: Owner) -> ScreeningRead:
    """How Screening stands: the model it calls and its thresholds, whether it can run (it
    needs a Google key, and a Target Title and an Acceptable Location in the Screening Rules),
    and how many open Pipeline postings wait to be screened. Without a Google key they are
    stored unscreened, with no keyword rule in its place."""
    return ScreeningRead.of(await screening.backlog(session, owner_id=owner))


@router.get("/job-postings/{job_posting_id}/screenings")
async def list_posting_screenings(
    job_posting_id: int, session: Session, owner: Owner
) -> list[ScreeningRunRead]:
    """Every Screening run of the posting, the latest first, each with what it came to then. None
    for a Manual Entry, which is never screened. How the posting stands now, and today's
    thresholds, come with the posting itself."""
    posting = await job_posting_or_404(session, owner, job_posting_id)
    return [
        ScreeningRunRead.of(run, focus_only=focuses_alone)
        for run, focuses_alone in await screening.history(session, posting)
    ]


@router.post("/screening/thresholds-preview")
async def preview_posting_thresholds(
    body: PostingThresholdsBody, session: Session, owner: Owner
) -> ThresholdsPreviewRead:
    """What saving these posting thresholds would do to the open Pipeline postings, judged
    from the scores they have: free, it calls no model, and it saves and queues nothing."""
    found = await tuning.preview(session, owner_id=owner, thresholds=body.thresholds())
    return ThresholdsPreviewRead.of(found)


@router.put("/screening/posting-thresholds", status_code=204)
async def save_posting_thresholds(
    body: PostingThresholdsSave, session: Session, task_queue: TaskQueue, owner: Owner
) -> None:
    """Save the posting thresholds, and judge every pulled posting by them on the scores it
    has. A posting that newly passes title and location but was never asked the Focuses it
    needs is asked them alone, and screens in only if one fits. Refused, saving nothing, when
    that takes a Focus check not among `confirmed_focus_checks`: preview and confirm again.
    Refused too when the thresholds are for a model since switched away from."""
    with _refusals():
        await tuning.save_posting_thresholds(
            session,
            task_queue,
            owner_id=owner,
            model=body.model,
            thresholds=body.thresholds(),
            confirmed=set(body.confirmed_focus_checks),
        )


@router.put("/screening/discovery-thresholds", status_code=204)
async def save_discovery_thresholds(
    body: DiscoveryThresholdsSave, session: Session, owner: Owner
) -> None:
    """Save the thresholds for the boards Discovery finds from now on. It checks nothing
    again: the Watchlist, earlier decisions and every posting stay as they are. Refused when
    the thresholds are for a model since switched away from."""
    with _refusals():
        await tuning.save_discovery_thresholds(
            session, owner_id=owner, model=body.model, thresholds=body.thresholds()
        )


@router.put("/screening/model", status_code=204)
async def switch_screening_model(
    body: ScreeningModelSave, session: Session, task_queue: TaskQueue, owner: Owner
) -> None:
    """Screen with another model from now on. All five thresholds go back to those shipped for
    it, and every open Pipeline posting is screened again; boards already decided are not
    checked again. Changes nothing for the model in use already."""
    with _refusals():
        await tuning.switch_model(session, task_queue, owner_id=owner, model=body.model)


@contextmanager
def _refusals() -> Iterator[None]:
    """Map the Screening package's errors to HTTP."""
    try:
        yield
    except tuning.UnknownModel:
        raise HTTPException(
            status_code=422, detail="Screening has no thresholds for this model"
        ) from None
    except tuning.ModelSwitched:
        raise HTTPException(
            status_code=409,
            detail="The screening model was switched since: these thresholds were for another",
        ) from None
    except tuning.ChecksNotConfirmed as refusal:
        count = refusal.count
        checks = "1 Focus check" if count == 1 else f"{count} Focus checks"
        raise HTTPException(
            status_code=409,
            detail=f"Saving would start {checks} you have not confirmed: look at the numbers again",
        ) from None
