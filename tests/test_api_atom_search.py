"""症状原子搜索：复用 recall_atoms 粗筛。"""

import pytest

from api_support import make_client, make_container, sign_in
from tcm_api.app import create_app


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _app(fake_deps, tmp_path):
    return create_app(container=make_container(fake_deps, tmp_path))


@pytest.mark.anyio
async def test_search_reuses_coarse_screening(fake_deps, tmp_path) -> None:
    app = _app(fake_deps, tmp_path)
    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get(
            "/api/v1/catalog/atoms/search",
            params={"q": "胃脘隐痛"},
            headers=headers,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["query"] == "胃脘隐痛"
    assert body["atoms"][0]["atom_id"] == "L1-S001"
    assert set(body["atoms"][0]) == {"atom_id", "name", "score"}
    scores = [row["score"] for row in body["atoms"]]
    assert scores == sorted(scores, reverse=True)


@pytest.mark.anyio
async def test_empty_query_is_422(fake_deps, tmp_path) -> None:
    app = _app(fake_deps, tmp_path)
    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get(
            "/api/v1/catalog/atoms/search", params={"q": "   "}, headers=headers
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_query"


@pytest.mark.anyio
async def test_top_k_bounds_and_login(fake_deps, tmp_path) -> None:
    app = _app(fake_deps, tmp_path)
    async with make_client(app) as client:
        unauthorized = await client.get(
            "/api/v1/catalog/atoms/search", params={"q": "胃痛"}
        )
        headers = await sign_in(client)
        too_small = await client.get(
            "/api/v1/catalog/atoms/search",
            params={"q": "胃痛", "top_k": 0},
            headers=headers,
        )
        too_big = await client.get(
            "/api/v1/catalog/atoms/search",
            params={"q": "胃痛", "top_k": 51},
            headers=headers,
        )

    assert unauthorized.status_code == 401
    assert too_small.status_code == 422
    assert too_big.status_code == 422


@pytest.mark.anyio
async def test_search_does_not_write_sessions(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)
    async with make_client(app) as client:
        headers = await sign_in(client)
        user = container.db.get_user_by_username_with_hash("doctor_li")
        before = len(container.db.list_sessions(user["id"]))
        await client.get(
            "/api/v1/catalog/atoms/search", params={"q": "口苦"}, headers=headers
        )
        after = len(container.db.list_sessions(user["id"]))

    assert after == before
