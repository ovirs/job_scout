from collections.abc import Iterator
from contextlib import contextmanager

from fastapi import APIRouter, Depends, HTTPException

from job_scout.llm.interface import PROVIDERS, Provider
from job_scout.model_prices.domain import NoShippedPrice
from job_scout.routing import Lister, Owner, Session, TaskQueue
from job_scout.settings import caps, prices, switches
from job_scout.settings import domain as settings
from job_scout.settings.schemas import (
    DefaultRead,
    DefaultsSave,
    FirstRunBudgetRead,
    FirstRunBudgetSave,
    ModelPriceSave,
    ModelPricesRead,
    ModelsRead,
    OfferedModelRead,
    PaidTierSave,
    ProviderCapSave,
    ProviderKeySave,
    ProviderRead,
    SetupRead,
    ShowSnapshotsSave,
    StageSwitchesRead,
    StageSwitchSave,
)
from job_scout.settings.switches import SwitchedStage

router = APIRouter(prefix="/api")


@router.get("/setup")
async def get_setup(session: Session, owner: Owner) -> SetupRead:
    """Whether the owner has set up a Provider, and a default model for every step; until
    they have both, the app shows only the setup screen."""
    return SetupRead(
        has_provider=await settings.has_provider(session, owner_id=owner),
        has_defaults=await settings.has_defaults(session, owner_id=owner),
    )


@router.get("/settings/providers")
async def list_providers(session: Session, lister: Lister, owner: Owner) -> list[ProviderRead]:
    """Every Provider, whether it can be set up yet, the owner's key for it, masked, its Monthly
    Cap in dollars (25 unless the owner set another or turned it off), and what this month's
    calls that count toward it cost: all but a First Run's; and, for a Google key, whether it is on
    Google's paid tier."""
    return await _providers(session, lister, owner)


async def _providers(session: Session, lister: Lister, owner: Owner) -> list[ProviderRead]:
    keys = await settings.keys(session, owner_id=owner)
    use = await caps.use(session, owner_id=owner)
    return [
        ProviderRead.of(
            provider, keys.get(provider), use[provider], available=provider in lister.available
        )
        for provider in PROVIDERS
    ]


async def _provider(
    session: Session, lister: Lister, owner: Owner, provider: Provider
) -> ProviderRead:
    found = await _providers(session, lister, owner)
    return next(each for each in found if each.provider == provider)


@router.put("/settings/providers/{provider}/key")
async def save_provider_key(
    provider: Provider,
    body: ProviderKeySave,
    session: Session,
    task_queue: TaskQueue,
    lister: Lister,
    owner: Owner,
) -> ProviderRead:
    """Save the owner's key for the Provider, replacing any earlier one; it takes effect on
    the next LLM call. Checked first by listing the Provider's models with it: a refused
    key is not saved, and the Provider's reason is returned. Refused for a Provider that
    is not available yet. A step with no default yet takes its recommended choice when the
    Provider offers it: Evaluation, Claude Sonnet 5.5 at medium effort. While the Provider
    refuses calls because of the account, one call is tried at once with the new key."""
    with _refusals():
        await settings.save_key(
            session, lister, task_queue, owner_id=owner, provider=provider, api_key=body.api_key
        )
    return await _provider(session, lister, owner, provider)


@router.put("/settings/providers/{provider}/paid-tier")
async def save_provider_paid_tier(
    provider: Provider, body: PaidTierSave, session: Session, lister: Lister, owner: Owner
) -> ProviderRead:
    """Say whether the Google key is on Google's paid tier; a new key is on the free one. From the
    next call, the worker keeps Decisions calls, Screening's and the board checks', to that tier's
    limits, and counts their cost at the model's price on the paid tier and as $0 on the free one;
    costs saved before stay as they are. The key is not checked again, and keeps when it was
    saved. Refused without a Google key, and for any other Provider."""
    with _refusals():
        await settings.save_paid_tier(
            session, owner_id=owner, provider=provider, paid_tier=body.paid_tier
        )
    return await _provider(session, lister, owner, provider)


@router.put("/settings/providers/{provider}/monthly-cap")
async def save_provider_monthly_cap(
    provider: Provider,
    body: ProviderCapSave,
    session: Session,
    lister: Lister,
    task_queue: TaskQueue,
    owner: Owner,
) -> ProviderRead:
    """Set the most the Provider may cost in a calendar month (UTC), in dollars, or null to turn
    the cap off. Every call counts toward it at the cost saved with it, except a First Run's.
    Once it is reached, automatic work on the Provider waits for the next month, or a higher
    cap, which resumes it at once; work the user starts goes ahead, and counts."""
    await caps.save(
        session, task_queue, owner_id=owner, provider=provider, monthly_cap=body.monthly_cap
    )
    return await _provider(session, lister, owner, provider)


@router.get("/settings/first-run-budget")
async def get_first_run_budget(session: Session, owner: Owner) -> FirstRunBudgetRead:
    """The First Run Budget in dollars, one amount for all First Runs (75 unless the owner set
    another or turned it off), and what their calls cost in all, whichever the Provider or the
    month."""
    return FirstRunBudgetRead.of(await caps.first_run_budget_use(session, owner_id=owner))


@router.put("/settings/first-run-budget")
async def save_first_run_budget(
    body: FirstRunBudgetSave, session: Session, task_queue: TaskQueue, owner: Owner
) -> FirstRunBudgetRead:
    """Set the most First Runs may cost, all together, in dollars, or null to turn the budget
    off. Once it is spent, First Runs' work waits until it is raised or turned off, which
    resumes it at once; it draws on no Monthly Cap. Other work goes on, as does work the user
    starts, neither of which draws on the budget."""
    await caps.save_first_run_budget(session, task_queue, owner_id=owner, budget=body.budget)
    return await get_first_run_budget(session, owner)


@router.get("/settings/stage-switches")
async def get_stage_switches(session: Session, owner: Owner) -> StageSwitchesRead:
    """Whether Screening, extraction and Evaluation are each switched on; all are unless the
    owner switched one off."""
    return StageSwitchesRead.of(await switches.switched_off(session, owner_id=owner))


@router.put("/settings/stage-switches/{stage}")
async def save_stage_switch(
    stage: SwitchedStage,
    body: StageSwitchSave,
    session: Session,
    task_queue: TaskQueue,
    owner: Owner,
) -> StageSwitchesRead:
    """Switch an automatic stage on or off, by itself. Off pauses it: its automatic work waits,
    with no call made, but for the calls under way, which finish; nothing is dropped, nor let past
    it. Back on, all its work due is queued at once, the newest published posting first. Work the
    user starts runs whatever the switches say."""
    await switches.save(session, task_queue, owner_id=owner, stage=stage, on=body.on)
    return await get_stage_switches(session, owner)


@router.delete("/settings/providers/{provider}/key", status_code=204)
async def remove_provider_key(provider: Provider, session: Session, owner: Owner) -> None:
    """Remove the owner's key for the Provider. Removing the last one returns the app to
    the setup screen."""
    with _refusals():
        await settings.remove_key(session, owner_id=owner, provider=provider)


@router.get("/models")
async def list_offered_models(
    session: Session, lister: Lister, owner: Owner
) -> list[OfferedModelRead]:
    """The models every picker offers: each Provider's listing for the owner's key, less
    the models the owner hid, and less dated snapshots unless the owner shows them. A
    listing is fetched again once it is a day old."""
    offered = await settings.offered(session, lister, owner_id=owner)
    return [OfferedModelRead.of(model) for model in offered]


@router.get("/settings/models")
async def list_models(session: Session, lister: Lister, owner: Owner) -> ModelsRead:
    """Each Provider's models for the owner's key, hidden ones included, and whether dated
    snapshots are offered. A listing is fetched again once it is a day old."""
    return ModelsRead.of(await settings.models(session, lister, owner_id=owner))


@router.post("/settings/models/refresh")
async def refresh_models(session: Session, lister: Lister, owner: Owner) -> ModelsRead:
    """Fetch every Provider's listing again now, as `list_models` returns it. A Provider
    that refuses keeps the list it gave before, with its reason."""
    return ModelsRead.of(await settings.models(session, lister, owner_id=owner, refresh=True))


@router.put("/settings/show-snapshots", status_code=204)
async def save_show_snapshots(body: ShowSnapshotsSave, session: Session, owner: Owner) -> None:
    """Offer dated snapshots, such as `gpt-5-2025-08-07`, in every picker, or stop."""
    await settings.show_snapshots(session, owner_id=owner, show=body.show_snapshots)


@router.put("/settings/hidden-models/{provider}/{model_id}", status_code=204)
async def hide_model(provider: Provider, model_id: str, session: Session, owner: Owner) -> None:
    """Hide the model from every picker; a hidden model cannot be used."""
    await settings.hide_model(session, owner_id=owner, provider=provider, model_id=model_id)


@router.delete("/settings/hidden-models/{provider}/{model_id}", status_code=204)
async def unhide_model(provider: Provider, model_id: str, session: Session, owner: Owner) -> None:
    """Offer the hidden model again."""
    await settings.unhide_model(session, owner_id=owner, provider=provider, model_id=model_id)


@router.get("/settings/defaults")
async def list_defaults(session: Session, lister: Lister, owner: Owner) -> list[DefaultRead]:
    """Each step's default model choice, which its runs take when queued, and why a run
    cannot take it now, if it cannot: its Provider's key is gone, or its model is hidden or
    no longer listed; whether its automatic work waits, its model having no price; and the
    choice recommended for the step, while it is offered. Read from the cached listing."""
    found = await settings.defaults(session, lister, owner_id=owner)
    return [DefaultRead.of(default) for default in found]


@router.put("/settings/defaults", status_code=204)
async def save_defaults(body: DefaultsSave, session: Session, lister: Lister, owner: Owner) -> None:
    """Make each choice given its step's default; a step left out keeps its own. Refused,
    saving none, when one is not offered, or its model does not take its effort, or has no
    price while the step runs automatically too."""
    with _refusals():
        await settings.save_defaults(session, lister, owner_id=owner, choices=body.choices())


@router.get("/settings/model-prices")
async def list_model_prices(session: Session, lister: Lister, owner: Owner) -> ModelPricesRead:
    """What each model charges now, in dollars per million tokens, by Provider, those with no
    price first: the owner's own price, or else the one shipped with the app. Every model
    offered is listed, and every one a price is missing for."""
    return ModelPricesRead.of(await prices.listed(session, lister, owner_id=owner))


@router.put("/settings/model-prices/{provider}/{model_id}", status_code=204)
async def save_model_price(
    provider: Provider,
    model_id: str,
    body: ModelPriceSave,
    session: Session,
    lister: Lister,
    task_queue: TaskQueue,
    owner: Owner,
) -> None:
    """Set the owner's price for a model listed, in place of the shipped one if it has one.
    Costs saved before stay as they are; a model's first price also works out the costs of its
    earlier calls, and resumes the automatic work waiting for it."""
    with _refusals():
        await prices.save(
            session,
            lister,
            task_queue,
            owner_id=owner,
            provider=provider,
            model=model_id,
            price=body.price(),
        )


@router.delete("/settings/model-prices/{provider}/{model_id}", status_code=204)
async def reset_model_price(
    provider: Provider, model_id: str, session: Session, owner: Owner
) -> None:
    """Drop the owner's price for a model, which has the shipped one again; saved costs stay.
    Refused for a model with no shipped price, which would be left with none."""
    with _refusals():
        await prices.reset(session, owner_id=owner, provider=provider, model=model_id)


async def require_set_up(session: Session, owner: Owner) -> None:
    """For any route that starts an LLM run: a 409 while the owner has no Provider, or a
    step has no default."""
    with _refusals():
        await settings.require_set_up(session, owner_id=owner)


# Add to a route that starts an LLM run, as `dependencies=[SET_UP]`
SET_UP = Depends(require_set_up)


@contextmanager
def run_choice_refusals() -> Iterator[None]:
    """For any route that starts an LLM run with the user's model choice: a 422 when the
    choice given cannot be used, and a 409 when none is given and the one the run would
    take instead cannot be."""
    try:
        yield
    except settings.NotUsable as refusal:
        raise HTTPException(status_code=422, detail=str(refusal)) from None
    except settings.NoUsableChoice as refusal:
        raise HTTPException(status_code=409, detail=str(refusal)) from None


@contextmanager
def _refusals() -> Iterator[None]:
    """Map the Settings package's errors to HTTP."""
    try:
        yield
    except settings.NoSuchKey:
        raise HTTPException(status_code=404, detail="No key for this Provider") from None
    except prices.NoSuchModel:
        raise HTTPException(
            status_code=404, detail="No Provider offers this model: refresh the models first"
        ) from None
    except NoShippedPrice:
        raise HTTPException(
            status_code=409, detail="This model has no shipped price to go back to"
        ) from None
    except (settings.Refused, settings.NotUsable, settings.NoTiers) as refusal:
        raise HTTPException(status_code=422, detail=str(refusal)) from None
    except (settings.NotAvailable, settings.NoProvider, settings.NoDefaults) as refusal:
        raise HTTPException(status_code=409, detail=str(refusal)) from None
