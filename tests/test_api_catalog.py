import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container, sign_in


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_catalog_lists_only_symptom_atoms(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/catalog/symptoms", headers=headers)

    assert response.status_code == 200
    atoms = response.json()["atoms"]
    assert {a["atom_id"] for a in atoms} == {
        "L1-S001", "L1-S002", "L1-S003", "L1-S004",
        "L1-S005", "L1-S006", "L1-S007",
    }
    assert all(a["name"] for a in atoms)
    container.close()


@pytest.mark.anyio
async def test_catalog_requires_login(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        response = await client.get("/api/v1/catalog/symptoms")

    assert response.status_code == 401
    container.close()
