"""The webapp's HTTP API. Serve with `uvicorn job_scout.app:create_app --factory`."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import httpx2
from fastapi import FastAPI

from job_scout import tables  # noqa: F401  # registers every table before the first query
from job_scout.activity.routes import router as activity
from job_scout.applications.routes import router as applications
from job_scout.clippings.routes import router as clippings
from job_scout.config import Settings
from job_scout.costs.routes import router as costs
from job_scout.cover_letters.routes import router as cover_letters
from job_scout.discovery.routes import router as discovery
from job_scout.etl_api.routes import router as etl_api
from job_scout.evaluations.routes import router as evaluations
from job_scout.job_postings.routes import router as job_postings
from job_scout.leads.routes import router as leads
from job_scout.llm.interface import ModelLister
from job_scout.llm.providers import ProviderModelLister
from job_scout.llm_runs.routes import router as waits
from job_scout.llm_usage.routes import router as llm_usage
from job_scout.notes.routes import router as notes
from job_scout.pipeline_extraction.routes import router as pipeline_extraction
from job_scout.posting_view.prototype import router as prototype
from job_scout.posting_view.routes import router as posting_view
from job_scout.runtime import LLM_TASKS, open_runtime
from job_scout.screening.routes import router as screening
from job_scout.screening_rules.routes import router as screening_rules
from job_scout.search_providers.routes import router as search_providers
from job_scout.settings.routes import router as settings_routes
from job_scout.user_inputs.routes import router as user_inputs
from job_scout.watchlist.routes import router as watchlist
from job_scout.watchlist_view.routes import router as watchlist_view

# Each package's routes, in the order the OpenAPI schema lists them
ROUTERS = [
    posting_view,
    prototype,
    applications,  # the Triage route included, first
    notes,
    job_postings,
    evaluations,
    pipeline_extraction,  # evaluating a screened-out posting anyway
    cover_letters,
    clippings,
    user_inputs,
    screening_rules,
    screening,  # how Screening stands, shown in Settings and a banner
    settings_routes,
    llm_usage,  # what the LLM calls used, shown in Settings
    costs,  # what a month cost, on the Costs page
    waits,  # why automatic work waits, shown in a banner
    activity,  # what the background work is doing, on the Activity page
    search_providers,
    watchlist_view,  # the Watchlist page: its companies, with what each brings in
    watchlist,
    discovery,  # the Searches screen, and Discovery's Setting
    leads,
    etl_api,  # what the ETL calls, with its service credential
]


def create_app(
    settings: Settings | None = None,
    *,
    model_lister: ModelLister | None = None,
    search_transport: httpx2.AsyncBaseTransport | None = None,
) -> FastAPI:
    """The API; a key is checked by listing its Provider's models, through the Providers'
    APIs unless another `model_lister` is given, and a Search Provider's key by one search
    request, over `search_transport` when given (in tests)."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        nonlocal settings
        settings = settings or Settings()  # read from the environment
        async with open_runtime(settings) as runtime:
            app.state.sessions = runtime.sessions
            app.state.task_queue = runtime.task_queue
            app.state.llm_tasks = LLM_TASKS
            app.state.model_lister = model_lister or ProviderModelLister()
            app.state.search_transport = search_transport
            app.state.etl_service_token = settings.etl_service_token
            app.state.worker_slots = settings.worker_concurrency
            yield

    app = FastAPI(
        title="Job Scout",
        lifespan=lifespan,
        # Operation ids name the generated client's functions
        generate_unique_id_function=lambda route: route.name,
    )
    for router in ROUTERS:
        app.include_router(router)
    return app
