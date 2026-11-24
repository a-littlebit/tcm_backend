import pytest

from api_support import make_app, make_client, make_container


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_healthz(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = make_app(container)

    async with make_client(app) as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["bundle_version"] == "test"
    assert body["llm"] is False
    container.close()
