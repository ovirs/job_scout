"""The frontend's Caddy proxies the user-facing API but refuses the ETL-facing one, whose
Endpoint 4 hands out the Search Providers' keys in full (ADR 0006). Runs the frontend's own
Caddyfile on the image its Dockerfile serves with, in front of an API that is not there: Caddy
answers 502 to what it would proxy, and 404 to what it refuses."""

from collections.abc import Iterator

import httpx
import pytest
from conftest import FRONTEND
from testcontainers.core.container import DockerContainer
from testcontainers.core.wait_strategies import HttpWaitStrategy

PORT = 5173


@pytest.fixture(scope="module")
def proxy() -> Iterator[httpx.Client]:
    container = (
        DockerContainer("caddy:2-alpine")
        .with_env("API_URL", "http://127.0.0.1:1")
        .with_volume_mapping(str(FRONTEND / "Caddyfile"), "/etc/caddy/Caddyfile", "ro")
        .with_exposed_ports(PORT)
        .waiting_for(HttpWaitStrategy(PORT, "/api/searches").for_status_code(502))
    )
    with container as running:
        host = f"{running.get_container_host_ip()}:{running.get_exposed_port(PORT)}"
        with httpx.Client(base_url=f"http://{host}") as client:
            yield client


@pytest.mark.parametrize(
    "path",
    [
        "/api/etl/searches",
        "/api/etl/",
        "/api/etl/boards/snapshots",
        "/api/%65tl/searches",
        "/api/etl%2Fsearches",
        "//api//etl/searches",
        "/api/x/../etl/searches",
        "/API/ETL/searches",
    ],
)
@pytest.mark.parametrize("method", ["GET", "POST"])
def test_the_etl_facing_api_is_refused(proxy: httpx.Client, method: str, path: str) -> None:
    # Sent as written: a URL given as text would be tidied first
    url = proxy.base_url.copy_with(raw_path=path.encode())

    assert proxy.request(method, url).status_code == 404


@pytest.mark.parametrize("path", ["/api/searches", "/api/settings/search-providers"])
def test_the_user_facing_api_is_proxied(proxy: httpx.Client, path: str) -> None:
    assert proxy.get(path).status_code == 502
