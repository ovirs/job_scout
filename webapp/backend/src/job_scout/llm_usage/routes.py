from datetime import UTC, datetime

from fastapi import APIRouter

from job_scout.llm_usage import domain as llm_usage
from job_scout.llm_usage.schemas import LlmUsageRead
from job_scout.months import month_of, start
from job_scout.routing import Owner, Session

router = APIRouter(prefix="/api")


@router.get("/settings/llm-usage")
async def get_llm_usage(session: Session, owner: Owner) -> LlmUsageRead:
    """The tokens the owner's LLM calls used this calendar month in UTC, and what they cost in
    dollars, per Provider, model and step: every call a Provider answered, failed ones and
    retries included. A call of a model with no price has an unknown cost, counted apart."""
    now = datetime.now(UTC)
    tokens = await llm_usage.month_tokens(session, owner_id=owner, now=now)
    return LlmUsageRead.of(start(month_of(now)), tokens)
