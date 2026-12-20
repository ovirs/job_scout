from datetime import datetime

from pydantic import BaseModel

from job_scout.ats_registry.registry import BY_NAME
from job_scout.leads.models import Lead, Status


class LeadRead(BaseModel):
    id: int
    ats: str
    ats_label: str  # the ATS as the user reads it
    company_name: str
    posting_id: str
    url: str
    title: str | None  # null when no search provider gave one
    search_id: int  # the Search that found it first
    status: Status
    first_seen_at: datetime

    @classmethod
    def of(cls, lead: Lead) -> "LeadRead":
        return cls(
            id=lead.id,
            ats=lead.ats,
            ats_label=BY_NAME[lead.ats].label if lead.ats in BY_NAME else lead.ats,
            company_name=lead.company_name,
            posting_id=lead.posting_id,
            url=lead.url,
            title=lead.title,
            search_id=lead.search_id,
            status=lead.status,
            first_seen_at=lead.first_seen_at,
        )
