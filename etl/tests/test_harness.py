"""The Seam 2 harness itself: what later ETL tests rely on it for."""

import httpx2
import pytest
from conftest import WEBAPP, Etl, LiveInternetRefused


async def test_an_outside_service_answers_only_what_a_test_serves(etl: Etl) -> None:
    etl.outside.serve("google.serper.dev", lambda request: httpx2.Response(200, json={"ok": 1}))

    async with httpx2.AsyncClient(transport=etl.transport) as http:
        served = await http.post("https://google.serper.dev/search", json={"q": "x"})
        with pytest.raises(LiveInternetRefused):
            await http.get("https://boards-api.greenhouse.io/v1/boards/acme/jobs")

    assert served.json() == {"ok": 1}
    assert [str(request.url) for request in etl.outside.requests] == [
        "https://google.serper.dev/search",
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs",
    ]
    assert etl.webapp.requests == []


async def test_the_webapp_host_reaches_the_in_process_webapp(etl: Etl) -> None:
    async with httpx2.AsyncClient(transport=etl.transport, base_url=WEBAPP) as http:
        response = await http.post("/api/etl/searches/due", json={"batch_id": "1"})

    assert response.status_code == 401  # the real app, which wants the service credential
    assert etl.outside.requests == []
