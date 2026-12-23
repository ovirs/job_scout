from fastapi import APIRouter, HTTPException

from job_scout import queue
from job_scout.frequencies import FrequencySave
from job_scout.llm_runs import domain as llm_runs
from job_scout.llm_runs.schemas import LlmRunStart
from job_scout.routing import Lister, Owner, Session, TaskQueue
from job_scout.screening_rules import domain as screening_rules
from job_scout.screening_rules.schemas import ScreeningRulesRead, ScreeningRulesSave
from job_scout.screening_rules.tasks import SEARCH_WORDS
from job_scout.search_providers import fresh_runs
from job_scout.settings.routes import SET_UP, run_choice_refusals

router = APIRouter(prefix="/api")


@router.get("/screening-rules")
async def get_current_screening_rules(session: Session, owner: Owner) -> ScreeningRulesRead | None:
    """The current Screening Rules, or null while the user has saved none."""
    rules = await screening_rules.current(session, owner_id=owner)
    return None if rules is None else ScreeningRulesRead.of(rules)


@router.post("/screening-rules/versions", status_code=201)
async def save_screening_rules(
    body: ScreeningRulesSave, session: Session, task_queue: TaskQueue, lister: Lister, owner: Owner
) -> ScreeningRulesRead:
    """Save the whole set as a new version. A Target Title or Acceptable Location keeps its
    id when given it, and one left out is removed; an id not in the current set is refused.
    The LLM writes the search words of each location that is new or reworded and given none,
    in the background, with its step's default model; they are stored as a new version.
    Every open Pipeline posting is screened again against the new version, in the
    background, unless the save changed nothing Screening reads."""
    try:
        saved = await screening_rules.save(
            session, owner_id=owner, titles=body.titles(), locations=body.locations()
        )
    except screening_rules.NotInRules as refusal:
        raise HTTPException(status_code=422, detail=str(refusal)) from None
    await llm_runs.commit_and_enqueue(session, task_queue, lister, SEARCH_WORDS, *saved.runs)
    await queue.screen_soon(task_queue)
    return ScreeningRulesRead.of(await screening_rules.with_runs(session, saved.version))


@router.put("/screening-rules/target-titles/{target_title_id}/frequency")
async def save_target_title_frequency(
    target_title_id: int, body: FrequencySave, session: Session, owner: Owner
) -> ScreeningRulesRead:
    """Set how often Discovery searches for a Target Title of the current Screening Rules,
    from its next run: off makes no Searches for it, as weekly, every 3 days or daily brings
    them back. Not a new version, so nothing is screened again. For each Search on each ATS,
    the least frequent of the Target Title's, the ATS's and the Search Provider's frequencies
    wins, and off always wins. 404 for a title not in the current rules; 409, with the reason,
    when it would be longer than Serper's freshness filter, so that its Fresh Runs would miss
    days."""
    try:
        await screening_rules.set_frequency(
            session, owner_id=owner, target_title_id=target_title_id, frequency=body.frequency
        )
    except screening_rules.NoSuchTitle:
        raise HTTPException(status_code=404, detail="No such Target Title") from None
    except fresh_runs.FreshnessConflict as conflict:
        raise HTTPException(status_code=409, detail=str(conflict)) from None
    await session.commit()
    rules = await screening_rules.current(session, owner_id=owner)
    assert rules is not None  # it holds the title
    return ScreeningRulesRead.of(rules)


@router.get("/screening-rules/versions/{version_id}")
async def get_screening_rules_version(
    version_id: int, session: Session, owner: Owner
) -> ScreeningRulesRead:
    rules = await screening_rules.version(session, owner_id=owner, version_id=version_id)
    if rules is None:
        raise HTTPException(status_code=404, detail="No such version of the Screening Rules")
    return ScreeningRulesRead.of(rules)


@router.post(
    "/screening-rules/locations/{acceptable_location_id}/search-words",
    status_code=201,
    dependencies=[SET_UP],
)
async def write_search_words_again(
    acceptable_location_id: int,
    session: Session,
    task_queue: TaskQueue,
    lister: Lister,
    owner: Owner,
    body: LlmRunStart | None = None,
) -> ScreeningRulesRead:
    """Have the LLM write a location's search words again, once its last run failed, with
    the model choice given, or else the step's default. Refused while a run for it is under
    way, unless that one is stuck, and once it has search words: the user edits those."""
    try:
        run = await screening_rules.write_search_words_again(
            session, owner_id=owner, acceptable_location_id=acceptable_location_id
        )
    except screening_rules.NoSuchLocation:
        raise HTTPException(status_code=404, detail="No such Acceptable Location") from None
    except screening_rules.HasSearchWords:
        raise HTTPException(
            status_code=409, detail="This location has its search words: edit them instead"
        ) from None
    except llm_runs.RunUnderWay:
        raise HTTPException(
            status_code=409, detail="Its search words are being written already"
        ) from None
    with run_choice_refusals():
        await llm_runs.choose(
            session, lister, SEARCH_WORDS, run, None if body is None else body.choice()
        )
    await llm_runs.commit_and_enqueue(session, task_queue, lister, SEARCH_WORDS, run)
    rules = await screening_rules.current(session, owner_id=owner)
    assert rules is not None  # it holds the location
    return ScreeningRulesRead.of(rules)
