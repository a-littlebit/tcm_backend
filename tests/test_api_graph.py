"""图谱子图：会话驱动取种子、无 explorer 时 503。"""

import pytest

from tcm_api.app import create_app
from tcm_api.container import Container

from api_support import make_client, make_container, new_session, sign_in


class FakeExplorer:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def subgraph(self, seeds, depth: int, limit: int):
        self.calls.append({"seeds": list(seeds), "depth": depth, "limit": limit})
        return (
            [{
                "id": "TCM_Syndrome-S-01",
                "label": "寒热错杂",
                "group": "TCM_Syndrome",
                "title": {"name": "寒热错杂"},
                "labels": ["TCM_Syndrome"],
            }],
            [],
        )


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _container(fake_deps, tmp_path, explorer=None) -> Container:
    container = make_container(fake_deps, tmp_path)
    container.graph_explorer = explorer
    return container


@pytest.mark.anyio
async def test_subgraph_without_session_uses_random(fake_deps, tmp_path) -> None:
    explorer = FakeExplorer()
    container = _container(fake_deps, tmp_path, explorer)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/graph/subgraph", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["nodes"][0]["id"] == "TCM_Syndrome-S-01"
    assert body["nodes"][0]["color"]["background"]
    assert explorer.calls[0]["seeds"] == []
    container.close()


@pytest.mark.anyio
async def test_subgraph_uses_session_seed(fake_deps, tmp_path) -> None:
    explorer = FakeExplorer()
    container = _container(fake_deps, tmp_path, explorer)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        response = await client.get(
            f"/api/v1/graph/subgraph?session_id={sid}", headers=headers
        )

    assert response.status_code == 200
    assert explorer.calls[0]["depth"] == 2
    container.close()


@pytest.mark.anyio
async def test_subgraph_requires_explorer(fake_deps, tmp_path) -> None:
    container = _container(fake_deps, tmp_path, None)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/graph/subgraph", headers=headers)

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "graph_unavailable"
    container.close()


@pytest.mark.anyio
async def test_subgraph_rejects_bad_limit(fake_deps, tmp_path) -> None:
    container = _container(fake_deps, tmp_path, FakeExplorer())
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/graph/subgraph?limit=999",
                                    headers=headers)

    assert response.status_code == 422
    container.close()
