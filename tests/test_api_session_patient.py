"""会话与患者的连接：创建校验、列表带患者与 has_emr、快照外层带患者。"""

import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container, new_session, sign_in


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


async def _make_patient(client, headers, name="张三") -> str:
    response = await client.post("/api/v1/patients", json={"name": name},
                                 headers=headers)
    return response.json()["patient"]["id"]


@pytest.mark.anyio
async def test_session_with_patient_shows_it_everywhere(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        pid = await _make_patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)

        snapshot = (await client.get(f"/api/v1/sessions/{sid}", headers=headers)).json()
        listed = (await client.get("/api/v1/sessions", headers=headers)).json()
        patients = (await client.get("/api/v1/patients", headers=headers)).json()

    assert snapshot["patient"]["name"] == "张三"
    item = listed["sessions"][0]
    assert item["patient"]["id"] == pid
    assert item["has_emr"] is False
    assert patients["patients"][0]["visit_count"] == 1
    container.close()


@pytest.mark.anyio
async def test_unknown_patient_rejected(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.post("/api/v1/sessions",
                                     json={"title": "x", "patient_id": "nope"},
                                     headers=headers)

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "patient_not_found"
    container.close()


@pytest.mark.anyio
async def test_other_doctors_patient_rejected(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        alice = await sign_in(client, "doctor_a")
        bob = await sign_in(client, "doctor_b")
        pid = await _make_patient(client, alice)
        response = await client.post("/api/v1/sessions",
                                     json={"title": "x", "patient_id": pid},
                                     headers=bob)

    assert response.status_code == 404
    container.close()


@pytest.mark.anyio
async def test_session_without_patient_is_allowed(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        snapshot = (await client.get(f"/api/v1/sessions/{sid}", headers=headers)).json()

    assert snapshot["patient"] is None
    container.close()
