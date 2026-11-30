import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container, new_session, sign_in


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def app(fake_deps, tmp_path):
    container = make_container(fake_deps, tmp_path)
    application = create_app(container=container)
    yield application
    container.close()


@pytest.mark.anyio
async def test_snapshot_of_new_session_is_created_and_empty(app) -> None:
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.get(f"/api/v1/sessions/{session_id}", headers=headers)

    assert response.status_code == 200
    body = response.json()
    assert body["session_id"] == session_id
    assert body["stage"] == "created"
    assert body["busy"] is False
    assert body["run"] is None
    assert body["messages"] == [] and body["evidence"] == []


@pytest.mark.anyio
async def test_snapshot_has_all_contract_fields(app) -> None:
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        body = (
            await client.get(f"/api/v1/sessions/{session_id}", headers=headers)
        ).json()

    expected = {
        "session_id", "stage", "version", "busy", "run", "frozen", "active_run",
        "messages", "evidence", "other_mentions", "diagnosis", "followup",
        "formulas", "ancient", "selected_formula", "patient", "emr",
    }
    assert set(body) == expected


@pytest.mark.anyio
async def test_invalid_session_id_rejected(app) -> None:
    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/sessions/bad%20id!", headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_session_id"


@pytest.mark.anyio
async def test_snapshot_requires_login(app) -> None:
    async with make_client(app) as client:
        response = await client.get("/api/v1/sessions/anything")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_bearer"
