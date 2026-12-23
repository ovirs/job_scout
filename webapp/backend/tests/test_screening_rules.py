"""Screening Rules: Target Titles with their Focuses, and Acceptable Locations with the search
words an LLM writes for them, saved as one versioned User Input."""

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
import pytest
from conftest import DEFAULT_CHOICE

from job_scout.llm.fake import FakeLlm
from job_scout.llm.interface import Failure
from job_scout.screening_rules.search_words import LocationSearchWords

RunTasks = Callable[[], Awaitable[None]]

STAFF = "Staff Software Engineer"
DATA = "Data Engineer"
BACKEND_FOCUS = {
    "centres_on": "backend work on APIs and data services",
    "is_not": "a specialized subfield such as infrastructure or machine learning",
}
REMOTE_US = "remote in US"
NYC = "remote, hybrid or on-site in New York City"


def title(name: str, **fields: Any) -> dict[str, Any]:
    return {"title": name, **fields}


def location(text: str, **fields: Any) -> dict[str, Any]:
    return {"location": text, **fields}


async def save(
    client: httpx.AsyncClient,
    target_titles: list[dict[str, Any]],
    acceptable_locations: list[dict[str, Any]] | None = None,
) -> httpx.Response:
    return await client.post(
        "/api/screening-rules/versions",
        json={
            "target_titles": target_titles,
            "acceptable_locations": acceptable_locations or [],
        },
    )


async def saved(
    client: httpx.AsyncClient,
    target_titles: list[dict[str, Any]],
    acceptable_locations: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    response = await save(client, target_titles, acceptable_locations)
    assert response.status_code == 201, response.text
    rules: dict[str, Any] = response.json()
    return rules


async def current(client: httpx.AsyncClient) -> dict[str, Any] | None:
    response = await client.get("/api/screening-rules")
    assert response.status_code == 200
    rules: dict[str, Any] | None = response.json()
    return rules


def as_saved(rules: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """The rules as they are saved again: each title and location with its id."""
    titles = [
        {key: entry[key] for key in ("id", "title", "focuses")} for entry in rules["target_titles"]
    ]
    locations = [
        {key: entry[key] for key in ("id", "location", "search_words")}
        for entry in rules["acceptable_locations"]
    ]
    return titles, locations


def search_words(rules: dict[str, Any] | None) -> dict[str, list[str] | None]:
    assert rules is not None
    return {entry["location"]: entry["search_words"] for entry in rules["acceptable_locations"]}


# Versions of the set


async def test_there_are_no_screening_rules_until_the_user_saves_some(
    client: httpx.AsyncClient,
) -> None:
    assert await current(client) is None


async def test_every_save_creates_a_new_version_and_the_current_one_is_identifiable(
    client: httpx.AsyncClient,
) -> None:
    first = await saved(client, [title(STAFF, focuses=[BACKEND_FOCUS])])
    second = await saved(client, [*as_saved(first)[0], title(DATA)])

    now = await current(client)

    assert now == second
    assert (first["number"], second["number"]) == (1, 2)
    assert first["id"] != second["id"]
    staff, data = second["target_titles"]
    assert staff == {**first["target_titles"][0]}
    assert staff["title"] == STAFF
    assert staff["frequency"] == "daily"  # a new title is searched for daily
    assert staff["focuses"] == [BACKEND_FOCUS]
    assert data == {"id": data["id"], "title": DATA, "frequency": "daily", "focuses": []}

    earlier = await client.get(f"/api/screening-rules/versions/{first['id']}")
    assert earlier.status_code == 200
    assert earlier.json() == first


async def test_saving_the_same_rules_again_still_creates_a_new_version(
    client: httpx.AsyncClient,
) -> None:
    first = await saved(client, [title(STAFF)])
    titles, locations = as_saved(first)

    again = await saved(client, titles, locations)

    assert again["number"] == 2
    assert again["target_titles"] == first["target_titles"]


async def test_an_edited_target_title_keeps_its_id_and_a_removed_one_stays_in_earlier_versions(
    client: httpx.AsyncClient,
) -> None:
    before = await saved(client, [title("Staff Engineer"), title(DATA)])
    staff, data = before["target_titles"]

    after = await saved(
        client,
        [
            {
                **staff,
                "title": STAFF,
                "focuses": [BACKEND_FOCUS, {"centres_on": "data platforms"}],
            }
        ],
    )

    assert after["target_titles"] == [
        {
            "id": staff["id"],
            "title": STAFF,
            "frequency": "daily",
            "focuses": [BACKEND_FOCUS, {"centres_on": "data platforms", "is_not": None}],
        }
    ]
    earlier = (await client.get(f"/api/screening-rules/versions/{before['id']}")).json()
    assert earlier["target_titles"] == [staff, data]

    # A removed Target Title cannot be brought back by its id
    revived = await save(client, [*as_saved(after)[0], data])
    assert revived.status_code == 422
    assert await current(client) == after


async def set_frequency(
    client: httpx.AsyncClient, target_title_id: int, frequency: str
) -> httpx.Response:
    return await client.put(
        f"/api/screening-rules/target-titles/{target_title_id}/frequency",
        json={"frequency": frequency},
    )


async def test_how_often_a_title_is_searched_for_changes_without_a_new_version(
    client: httpx.AsyncClient,
) -> None:
    first = await saved(client, [title(STAFF), title(DATA)], [location(REMOTE_US)])
    staff, data = first["target_titles"]

    response = await set_frequency(client, data["id"], "weekly")

    assert response.status_code == 200, response.text
    now = await current(client)
    assert response.json() == now
    assert now is not None
    assert (now["id"], now["number"], now["created_at"]) == (
        first["id"],
        first["number"],
        first["created_at"],
    )
    assert [entry["frequency"] for entry in now["target_titles"]] == ["daily", "weekly"]
    # Kept with the title, not with a version: a later save keeps it
    later = await saved(client, *as_saved(now))
    assert [entry["frequency"] for entry in later["target_titles"]] == ["daily", "weekly"]


@pytest.mark.parametrize("frequency", ["off", "weekly", "every_3_days", "daily"])
async def test_each_frequency_can_be_set(client: httpx.AsyncClient, frequency: str) -> None:
    (staff,) = (await saved(client, [title(STAFF)]))["target_titles"]

    response = await set_frequency(client, staff["id"], frequency)

    assert response.status_code == 200, response.text
    assert response.json()["target_titles"][0]["frequency"] == frequency


async def test_a_frequency_for_no_title_of_the_current_rules_or_of_no_kind_is_refused(
    client: httpx.AsyncClient,
) -> None:
    assert (await set_frequency(client, 1, "daily")).status_code == 404  # no rules yet
    before = await saved(client, [title(STAFF), title(DATA)])
    staff, data = before["target_titles"]
    await saved(client, [staff])  # Data Engineer removed

    assert (await set_frequency(client, data["id"], "daily")).status_code == 404
    assert (await set_frequency(client, staff["id"], "hourly")).status_code == 422
    rules = await current(client)
    assert rules is not None
    assert [entry["frequency"] for entry in rules["target_titles"]] == ["daily"]


async def test_the_order_the_user_gives_is_kept(client: httpx.AsyncClient) -> None:
    first = await saved(client, [title(STAFF), title(DATA)], [location(NYC, search_words=["NYC"])])
    staff, data = as_saved(first)[0]

    reordered = await saved(
        client, [data, staff], [location(REMOTE_US, search_words=["remote"]), *as_saved(first)[1]]
    )

    assert [entry["title"] for entry in reordered["target_titles"]] == [DATA, STAFF]
    assert [entry["location"] for entry in reordered["acceptable_locations"]] == [REMOTE_US, NYC]


async def test_a_blank_is_not_entry_is_stored_as_none(client: httpx.AsyncClient) -> None:
    rules = await saved(client, [title(STAFF, focuses=[{"centres_on": "APIs", "is_not": "  "}])])

    assert rules["target_titles"][0]["focuses"] == [{"centres_on": "APIs", "is_not": None}]


async def test_invalid_rules_are_refused_and_nothing_is_saved(client: httpx.AsyncClient) -> None:
    before = await saved(client, [title(STAFF)], [location(NYC, search_words=["New York"])])
    staff_id = before["target_titles"][0]["id"]
    nyc_id = before["acceptable_locations"][0]["id"]

    refused = [
        await save(client, [title("  ")]),
        await save(client, [title(STAFF, focuses=[{"centres_on": " ", "is_not": "ML"}])]),
        await save(client, [title(STAFF), title(" staff software engineer ")]),
        await save(client, [], [location(" ")]),
        await save(
            client, [], [location(NYC), location("Remote, hybrid or on-site in new york city")]
        ),
        await save(client, [], [location(NYC, search_words=["New York", "NYC", "Manhattan"])]),
        await save(client, [], [location(NYC, search_words=["New York", " new york"])]),
        await save(client, [], [location(NYC, search_words=["  "])]),
        await save(client, [{"id": staff_id + 100, "title": STAFF}]),
        await save(client, [], [{"id": nyc_id + 100, "location": NYC}]),
        # One id given twice
        await save(client, [{"id": staff_id, "title": STAFF}, {"id": staff_id, "title": DATA}]),
    ]

    assert [response.status_code for response in refused] == [422] * len(refused)
    assert await current(client) == before


async def test_another_owners_version_is_not_found(client: httpx.AsyncClient) -> None:
    missing = await client.get("/api/screening-rules/versions/12345")

    assert missing.status_code == 404


# Search words


async def test_saving_a_location_generates_its_search_words_in_the_background(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.location_search_words.respond_with(
        LocationSearchWords(search_words=["remote", "United States"])
    )

    rules = await saved(client, [title(STAFF)], [location(REMOTE_US)])

    remote = rules["acceptable_locations"][0]
    assert remote["search_words"] is None
    assert remote["search_words_run"] == {"status": "queued", "failure": None}

    await run_queued_tasks()

    assert fake_llm.location_search_words.calls == [REMOTE_US]
    # The step's own default model choice from Settings
    assert [choice for choice, _ in fake_llm.connections] == [DEFAULT_CHOICE]
    now = await current(client)
    assert now is not None
    # The words written are a change of the set: a new version, the rest of it as saved
    assert now["number"] == rules["number"] + 1
    assert now["target_titles"] == rules["target_titles"]
    assert now["acceptable_locations"] == [
        {
            "id": remote["id"],
            "location": REMOTE_US,
            "search_words": ["remote", "United States"],
            "search_words_run": {"status": "done", "failure": None},
        }
    ]


async def test_search_words_the_user_gives_are_kept_and_none_are_generated(
    client: httpx.AsyncClient,
    fake_llm: FakeLlm,
    run_queued_tasks: RunTasks,
    queued_tasks: Callable[[], Awaitable[list[str]]],
) -> None:
    rules = await saved(client, [], [location(NYC, search_words=[" New York "])])

    assert await queued_tasks() == []
    await run_queued_tasks()

    assert fake_llm.location_search_words.calls == []
    assert rules["acceptable_locations"][0]["search_words"] == ["New York"]
    assert rules["acceptable_locations"][0]["search_words_run"] is None
    assert await current(client) == rules


async def test_the_user_edits_generated_words_and_an_unchanged_location_keeps_its_own(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.location_search_words.respond_with(LocationSearchWords(search_words=["New York"]))
    await saved(client, [], [location(NYC), location(REMOTE_US, search_words=["remote"])])
    await run_queued_tasks()
    generated = await current(client)
    assert generated is not None
    titles, (nyc, remote) = as_saved(generated)

    edited = await saved(client, titles, [{**nyc, "search_words": ["NYC", "New York"]}, remote])
    # Leaving the words out keeps the ones stored
    kept = await saved(client, titles, [{"id": nyc["id"], "location": NYC}, remote])
    await run_queued_tasks()

    assert search_words(edited) == {NYC: ["NYC", "New York"], REMOTE_US: ["remote"]}
    assert search_words(kept) == search_words(edited)
    assert search_words(await current(client)) == search_words(edited)
    assert fake_llm.location_search_words.calls == [NYC]


async def test_a_reworded_location_gets_new_search_words(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.location_search_words.respond_with(LocationSearchWords(search_words=["remote"]))
    await saved(client, [], [location("remote")])
    await run_queued_tasks()
    first = await current(client)
    assert first is not None
    (remote,) = as_saved(first)[1]

    fake_llm.location_search_words.respond_with(
        LocationSearchWords(search_words=["remote", "Canada"])
    )
    reworded = await saved(client, [], [{"id": remote["id"], "location": "remote in Canada"}])
    await run_queued_tasks()

    assert search_words(reworded) == {"remote in Canada": None}
    assert search_words(await current(client)) == {"remote in Canada": ["remote", "Canada"]}
    assert fake_llm.location_search_words.calls == ["remote", "remote in Canada"]


async def test_a_failed_generation_shows_why_and_can_be_retried(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.location_search_words.respond_with(Failure("rejected", "The model is gone"))
    rules = await saved(client, [], [location(REMOTE_US)])
    await run_queued_tasks()

    failed = await current(client)
    assert failed is not None
    assert failed["number"] == rules["number"]  # nothing was written
    (remote,) = failed["acceptable_locations"]
    assert remote["search_words"] is None
    assert remote["search_words_run"] == {
        "status": "failed",
        "failure": {"kind": "rejected", "reason": "The model is gone"},
    }

    fake_llm.location_search_words.respond_with(LocationSearchWords(search_words=["remote"]))
    retried = await client.post(f"/api/screening-rules/locations/{remote['id']}/search-words")
    assert retried.status_code == 201
    assert retried.json()["acceptable_locations"][0]["search_words_run"] == {
        "status": "queued",
        "failure": None,
    }
    again = await client.post(f"/api/screening-rules/locations/{remote['id']}/search-words")
    assert again.status_code == 409  # one is under way
    await run_queued_tasks()

    assert search_words(await current(client)) == {REMOTE_US: ["remote"]}
    # Once it has words, the user edits them rather than generating new ones
    done = await client.post(f"/api/screening-rules/locations/{remote['id']}/search-words")
    assert done.status_code == 409
    gone = await client.post("/api/screening-rules/locations/12345/search-words")
    assert gone.status_code == 404


async def test_a_failed_generation_leaves_the_user_to_type_the_words(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.location_search_words.respond_with(Failure("error", "Overloaded"))
    await saved(client, [], [location(REMOTE_US)])
    await run_queued_tasks()  # every attempt fails
    failed = await current(client)
    assert failed is not None
    (remote,) = as_saved(failed)[1]

    typed = await saved(client, [], [{**remote, "search_words": ["remote"]}])

    assert search_words(typed) == {REMOTE_US: ["remote"]}


async def test_words_the_user_sets_while_they_are_generated_are_not_overwritten(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    rules = await saved(client, [], [location(REMOTE_US)])
    (remote,) = as_saved(rules)[1]

    async def user_types_words(_: str) -> None:
        await saved(client, [], [{**remote, "search_words": ["USA"]}])

    fake_llm.location_search_words.while_answering(user_types_words)
    fake_llm.location_search_words.respond_with(LocationSearchWords(search_words=["remote"]))
    await run_queued_tasks()

    now = await current(client)
    assert search_words(now) == {REMOTE_US: ["USA"]}
    assert now is not None
    assert now["acceptable_locations"][0]["search_words_run"]["status"] == "failed"


async def test_words_for_a_location_reworded_or_removed_meanwhile_are_not_stored(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    rules = await saved(client, [], [location(REMOTE_US), location(NYC)])
    remote, _ = as_saved(rules)[1]

    async def user_rewords_and_removes(location_text: str) -> None:
        if location_text == REMOTE_US:
            await saved(client, [], [{**remote, "location": "remote in Canada"}])

    fake_llm.location_search_words.while_answering(user_rewords_and_removes)
    fake_llm.location_search_words.respond_with(
        LocationSearchWords(search_words=["remote", "United States"]),
        LocationSearchWords(search_words=["remote", "Canada"]),
    )
    await run_queued_tasks()

    # The words written for "remote in US" are dropped, and New York City's are never asked
    # for; only the words for the location as it reads now are stored
    assert fake_llm.location_search_words.calls == [REMOTE_US, "remote in Canada"]
    assert search_words(await current(client)) == {"remote in Canada": ["remote", "Canada"]}


async def test_the_llms_words_are_tidied_and_an_answer_with_none_fails_the_run(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    fake_llm.location_search_words.respond_with(
        LocationSearchWords(search_words=[" remote ", "Remote"])
    )
    await saved(client, [], [location("remote")])
    await run_queued_tasks()
    assert search_words(await current(client)) == {"remote": ["remote"]}

    fake_llm.location_search_words.respond_with(LocationSearchWords(search_words=[" ", ""]))
    await saved(client, [], [location(NYC)])
    await run_queued_tasks()

    now = await current(client)
    assert now is not None
    (nyc,) = now["acceptable_locations"]
    assert nyc["search_words"] is None
    assert nyc["search_words_run"]["failure"]["kind"] == "malformed"


async def test_a_location_saved_while_the_steps_default_cannot_be_used_fails_at_once(
    client: httpx.AsyncClient, fake_llm: FakeLlm, run_queued_tasks: RunTasks
) -> None:
    hidden = await client.put("/api/settings/hidden-models/anthropic/claude-opus-5-5")
    assert hidden.status_code == 204

    rules = await saved(client, [], [location(REMOTE_US)])
    await run_queued_tasks()

    run = rules["acceptable_locations"][0]["search_words_run"]
    assert run["status"] == "failed"
    assert run["failure"]["kind"] == "missing_input"
    assert "Settings" in run["failure"]["reason"]
    assert fake_llm.location_search_words.calls == []
