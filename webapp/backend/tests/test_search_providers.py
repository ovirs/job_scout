"""The Search Providers' keys: saved in Settings once the Search Provider accepts them, shown
only masked, and handed in full to the ETL alone, which searches with those and only those."""

import asyncio
import json
import logging
from typing import Any

import httpx
import httpx2
import psycopg
import pytest
from conftest import FakeSearchProviders
from sqlalchemy.exc import ProgrammingError
from test_searches import ask_due

from job_scout.config import Settings

KEY = "0123456789abcdef0123456789abcdef0123a1b2"
BRAVE_KEY = "BSAabcdefghijklmnopqrstuvwxyz9y8"

# What Brave answers an unknown key
BRAVE_REFUSAL = {
    "type": "ErrorResponse",
    "error": {
        "status": 422,
        "code": "SUBSCRIPTION_TOKEN_INVALID",
        "detail": "The provided subscription token is invalid.",
    },
}


async def save(
    client: httpx.AsyncClient, api_key: str, search_provider: str = "serper"
) -> httpx.Response:
    return await client.put(
        f"/api/settings/search-providers/{search_provider}/key", json={"api_key": api_key}
    )


async def remove(client: httpx.AsyncClient, search_provider: str = "serper") -> httpx.Response:
    return await client.delete(f"/api/settings/search-providers/{search_provider}/key")


async def shown(client: httpx.AsyncClient) -> dict[str, str | None]:
    """The Search Providers as Settings lists them: each one's masked key, in order."""
    response = await client.get("/api/settings/search-providers")
    assert response.status_code == 200
    return {
        entry["search_provider"]: entry["key"] and entry["key"]["masked"]
        for entry in response.json()
    }


async def handed_to_the_etl(client: httpx.AsyncClient) -> list[dict[str, Any]]:
    response = await ask_due(client)
    assert response.status_code == 200
    handed: list[dict[str, Any]] = response.json()["search_providers"]
    return handed


async def test_with_no_key_each_search_provider_is_listed_and_the_etl_is_handed_none(
    client: httpx.AsyncClient,
) -> None:
    response = await client.get("/api/settings/search-providers")

    assert response.json() == [
        # Serper searched through daily, and Brave weekly, unless the user says; 6 pages of 10
        # results on Serper and 2 of 20 on Brave, Fresh Runs on Serper only, and a Monthly Cap
        # of 2,000 requests on Serper and 900 on Brave
        {
            "search_provider": "serper",
            "name": "Serper",
            "key": None,
            "frequency": "daily",
            "pages": 6,
            "fresh_runs": {"freshness": "past_week", "full_sweep": "every_4_weeks"},
            "monthly_cap": 2000,
        },
        {
            "search_provider": "brave",
            "name": "Brave",
            "key": None,
            "frequency": "weekly",
            "pages": 2,
            "fresh_runs": None,
            "monthly_cap": 900,
        },
    ]
    assert await handed_to_the_etl(client) == []


async def test_a_saved_key_is_shown_only_masked_and_handed_in_full_to_the_etl(
    client: httpx.AsyncClient,
) -> None:
    saved = await save(client, f"  {KEY}\n")

    assert saved.status_code == 200
    assert saved.json()["key"]["masked"] == "012…a1b2"
    assert saved.json()["key"]["saved_at"]
    listed = await client.get("/api/settings/search-providers")
    assert KEY not in saved.text + listed.text
    assert await shown(client) == {"serper": "012…a1b2", "brave": None}
    assert await handed_to_the_etl(client) == [{"provider": "serper", "api_key": KEY}]


async def test_serper_comes_first_whichever_key_was_saved_first(client: httpx.AsyncClient) -> None:
    await save(client, BRAVE_KEY, "brave")
    await save(client, KEY, "serper")

    assert await handed_to_the_etl(client) == [
        {"provider": "serper", "api_key": KEY},
        {"provider": "brave", "api_key": BRAVE_KEY},
    ]


async def test_saving_a_serper_key_makes_one_search_request_with_it(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    await save(client, KEY)

    (request,) = fake_search_providers.requests
    assert (request.method, str(request.url)) == ("POST", "https://google.serper.dev/search")
    assert request.headers["X-API-KEY"] == KEY
    assert json.loads(request.content)["q"]


async def test_saving_a_brave_key_makes_one_search_request_with_it(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    await save(client, BRAVE_KEY, "brave")

    (request,) = fake_search_providers.requests
    assert (request.method, request.url.host, request.url.path) == (
        "GET",
        "api.search.brave.com",
        "/res/v1/web/search",
    )
    assert request.headers["X-Subscription-Token"] == BRAVE_KEY
    assert request.url.params["q"]


@pytest.mark.parametrize(
    ("search_provider", "answer", "reason"),
    [
        (
            "serper",
            httpx2.Response(403, json={"message": "Unauthorized.", "statusCode": 403}),
            "Serper refused the key: Unauthorized.",
        ),
        (
            "brave",
            httpx2.Response(422, json=BRAVE_REFUSAL),
            "Brave refused the key: The provided subscription token is invalid.",
        ),
        ("serper", httpx2.Response(403, text="Forbidden"), "Serper refused the key: Forbidden"),
        ("serper", httpx2.Response(403), "Serper refused the key: it answered 403"),
        ("serper", httpx2.Response(403, json=["?"]), 'Serper refused the key: ["?"]'),
        (
            "brave",
            httpx2.Response(429, json={"error": {"detail": "Request rate limit exceeded"}}),
            "Brave could not check the key, try again later: Request rate limit exceeded",
        ),
        (
            "serper",
            httpx2.Response(503, text="Unavailable"),
            "Serper could not check the key, try again later: Unavailable",
        ),
        (
            "serper",
            httpx2.ConnectTimeout("timed out"),
            "Serper could not be reached to check the key: ConnectTimeout",
        ),
    ],
    ids=[
        "serper-refusal",
        "brave-refusal",
        "text",
        "empty",
        "unknown-shape",
        "rate-limited",
        "unavailable",
        "unreachable",
    ],
)
async def test_a_key_that_is_not_accepted_is_not_saved_and_the_reason_is_returned(
    client: httpx.AsyncClient,
    fake_search_providers: FakeSearchProviders,
    search_provider: str,
    answer: httpx2.Response | httpx2.RequestError,
    reason: str,
) -> None:
    fake_search_providers.answer(answer)

    refused = await save(client, KEY, search_provider)

    assert refused.status_code == 422
    assert refused.json()["detail"] == reason
    assert await shown(client) == {"serper": None, "brave": None}
    assert await handed_to_the_etl(client) == []
    assert len(fake_search_providers.requests) == 1


async def test_a_refused_replacement_keeps_the_key_saved_before(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    await save(client, KEY)
    fake_search_providers.answer(httpx2.Response(403, json={"message": "Unauthorized."}))

    assert (await save(client, "another-key-0123456789")).status_code == 422

    assert await handed_to_the_etl(client) == [{"provider": "serper", "api_key": KEY}]


@pytest.mark.parametrize("not_a_key", ["two words 0123456789", "clé-0123456789", "nul\x000123456"])
async def test_a_key_no_header_can_hold_is_refused_without_a_request(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders, not_a_key: str
) -> None:
    refused = await save(client, not_a_key)

    assert refused.status_code == 422
    assert refused.json()["detail"] == (
        "This is not a Serper key: it holds spaces or characters no key has"
    )
    assert fake_search_providers.requests == []


async def test_a_replaced_key_takes_the_place_of_the_old_one(client: httpx.AsyncClient) -> None:
    await save(client, KEY)

    replaced = await save(client, "another-key-0123456789")

    assert replaced.status_code == 200
    assert await shown(client) == {"serper": "ano…6789", "brave": None}
    assert await handed_to_the_etl(client) == [
        {"provider": "serper", "api_key": "another-key-0123456789"}
    ]


async def test_a_removed_key_is_no_longer_handed_to_the_etl(client: httpx.AsyncClient) -> None:
    await save(client, KEY)
    await save(client, BRAVE_KEY, "brave")

    removed = await remove(client)

    assert removed.status_code == 204
    assert await shown(client) == {"serper": None, "brave": "BSA…z9y8"}
    assert await handed_to_the_etl(client) == [{"provider": "brave", "api_key": BRAVE_KEY}]


async def test_a_key_removed_while_its_replacement_is_checked_stays_removed(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    await save(client, KEY)
    release = fake_search_providers.hold()
    replacing = asyncio.create_task(save(client, "another-key-0123456789"))
    while len(fake_search_providers.requests) < 2:
        await asyncio.sleep(0.01)

    removing = asyncio.create_task(remove(client))
    await asyncio.wait({removing}, timeout=0.5)
    release.set()

    assert (await replacing).status_code == 200
    assert (await removing).status_code == 204
    assert await shown(client) == {"serper": None, "brave": None}
    assert await handed_to_the_etl(client) == []


async def test_of_two_keys_saved_at_once_the_later_one_is_kept(
    client: httpx.AsyncClient, fake_search_providers: FakeSearchProviders
) -> None:
    release = fake_search_providers.hold()
    earlier = asyncio.create_task(save(client, KEY))
    while not fake_search_providers.requests:
        await asyncio.sleep(0.01)

    later = asyncio.create_task(save(client, "another-key-0123456789"))
    await asyncio.wait({later}, timeout=0.5)
    release.set()

    assert (await earlier).status_code == (await later).status_code == 200
    assert await handed_to_the_etl(client) == [
        {"provider": "serper", "api_key": "another-key-0123456789"}
    ]


async def test_removing_a_key_the_owner_does_not_have_is_a_404(client: httpx.AsyncClient) -> None:
    removed = await remove(client)

    assert removed.status_code == 404
    assert removed.json()["detail"] == "No key for this Search Provider"


async def test_a_search_provider_the_app_does_not_know_is_refused(
    client: httpx.AsyncClient,
) -> None:
    assert (await save(client, KEY, "google")).status_code == 422


async def test_a_key_repeated_in_a_refusal_is_left_out_of_the_reason_and_the_logs(
    client: httpx.AsyncClient,
    fake_search_providers: FakeSearchProviders,
    caplog: pytest.LogCaptureFixture,
) -> None:
    fake_search_providers.answer(httpx2.Response(403, json={"message": f"No such key {KEY}"}))

    with caplog.at_level(logging.DEBUG):
        refused = await save(client, KEY)

    assert refused.json()["detail"] == "Serper refused the key: No such key [key]"
    assert KEY not in caplog.text


async def test_a_database_error_while_saving_a_key_does_not_hold_the_key(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    with psycopg.connect(settings.database_url) as conn:
        conn.execute("DROP TABLE search_provider_keys")

    # What the server would log
    with pytest.raises(ProgrammingError) as failure:
        await save(client, KEY)

    assert KEY not in str(failure.value)
