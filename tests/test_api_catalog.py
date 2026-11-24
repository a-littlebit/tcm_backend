"""症状目录：全部原子按「轴 → 类」分组。"""

import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container, sign_in


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _flatten(axes: dict) -> list[dict]:
    return [
        atom
        for axis in axes.values()
        for category in axis["categories"]
        for atom in category["atoms"]
    ]


@pytest.mark.anyio
async def test_catalog_groups_all_atoms_by_axis(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/catalog/atoms", headers=headers)

    assert response.status_code == 200
    axes = {axis["axis"]: axis for axis in response.json()["axes"]}
    assert set(axes) == {"问诊", "舌象", "脉象"}
    assert {a["atom_id"] for a in _flatten(axes)} == {
        "L1-S001", "L1-S002", "L1-S003", "L1-S004", "L1-S005", "L1-S006",
        "L1-S007", "L1-T001", "L1-T002", "L1-T003", "L1-P001",
    }
    first = axes["问诊"]["categories"][0]
    assert first["category"] and first["atoms"][0]["definition"]
    container.close()


@pytest.mark.anyio
async def test_catalog_requires_login(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        response = await client.get("/api/v1/catalog/atoms")

    assert response.status_code == 401
    container.close()


@pytest.mark.anyio
async def test_old_catalog_route_is_gone(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/catalog/symptoms", headers=headers)

    assert response.status_code == 404
    container.close()
