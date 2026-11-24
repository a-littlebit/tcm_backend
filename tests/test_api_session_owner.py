"""会话必须属于当前医生；别人的会话在我这里等于不存在。"""

import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def context(fake_deps, tmp_path):
    container = make_container(fake_deps, tmp_path)
    yield container, create_app(container=container)
    container.close()


async def _token(client, username: str) -> dict:
    await client.post("/api/v1/auth/register", json={
        "username": username, "password": "pass12345", "display_name": username,
    })
    token = (await client.post("/api/v1/auth/login", json={
        "username": username, "password": "pass12345",
    })).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.anyio
async def test_create_session_returns_usable_id(context) -> None:
    _, app = context
    async with make_client(app) as client:
        headers = await _token(client, "doctor_li")
        created = await client.post(
            "/api/v1/sessions", json={"title": "门诊1"}, headers=headers
        )

        assert created.status_code == 201
        session_id = created.json()["session_id"]

        snapshot = await client.get(f"/api/v1/sessions/{session_id}", headers=headers)

    assert snapshot.status_code == 200
    assert snapshot.json()["stage"] == "created"


@pytest.mark.anyio
async def test_other_doctor_gets_404(context) -> None:
    _, app = context
    async with make_client(app) as client:
        alice = await _token(client, "doctor_alice")
        bob = await _token(client, "doctor_bob")
        session_id = (
            await client.post("/api/v1/sessions", json={}, headers=alice)
        ).json()["session_id"]

        snapshot = await client.get(f"/api/v1/sessions/{session_id}", headers=bob)
        message = await client.post(
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "偷看"},
            headers=bob,
        )

    assert snapshot.status_code == 404
    assert snapshot.json()["error"]["code"] == "session_not_found"
    assert message.status_code == 404


@pytest.mark.anyio
async def test_unknown_session_is_404(context) -> None:
    _, app = context
    async with make_client(app) as client:
        headers = await _token(client, "doctor_li")
        response = await client.get("/api/v1/sessions/nope", headers=headers)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"


@pytest.mark.anyio
async def test_list_is_owner_scoped(context) -> None:
    _, app = context
    async with make_client(app) as client:
        alice = await _token(client, "doctor_alice")
        bob = await _token(client, "doctor_bob")
        await client.post("/api/v1/sessions", json={"title": "A1"}, headers=alice)
        await client.post("/api/v1/sessions", json={"title": "B1"}, headers=bob)

        a_list = (await client.get("/api/v1/sessions", headers=alice)).json()
        b_list = (await client.get("/api/v1/sessions", headers=bob)).json()

    assert a_list["total"] == 1
    assert [s["title"] for s in a_list["sessions"]] == ["A1"]
    assert b_list["total"] == 1
    assert [s["title"] for s in b_list["sessions"]] == ["B1"]


@pytest.mark.anyio
async def test_list_item_fields(context) -> None:
    _, app = context
    async with make_client(app) as client:
        headers = await _token(client, "doctor_li")
        await client.post("/api/v1/sessions", json={"title": "门诊1"}, headers=headers)
        body = (await client.get("/api/v1/sessions", headers=headers)).json()

    item = body["sessions"][0]
    assert set(item) == {
        "session_id", "title", "created_at", "updated_at",
        "stage", "evidence_count", "last_message", "patient", "has_emr",
    }
    assert item["stage"] == "created"
    assert item["evidence_count"] == 0
    assert item["last_message"] is None


@pytest.mark.anyio
async def test_limit_out_of_range_is_422(context) -> None:
    _, app = context
    async with make_client(app) as client:
        headers = await _token(client, "doctor_li")
        response = await client.get("/api/v1/sessions?limit=999", headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_query"
