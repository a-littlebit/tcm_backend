"""患者模块：建/查/改，跨医生一律 404。"""

import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container, sign_in


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_create_and_list_patients(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        created = await client.post("/api/v1/patients", json={
            "name": "张三", "gender": "男", "age": 42, "phone": "139",
            "past_history": "高血压", "allergy": "青霉素",
        }, headers=headers)
        assert created.status_code == 201
        patient = created.json()["patient"]
        assert patient["name"] == "张三" and patient["age"] == 42

        listed = await client.get("/api/v1/patients", headers=headers)

    assert listed.status_code == 200
    rows = listed.json()["patients"]
    assert rows[0]["id"] == patient["id"]
    assert rows[0]["past_history"] == "高血压"
    assert rows[0]["visit_count"] == 0      # 还没建会话
    container.close()


@pytest.mark.anyio
async def test_patient_is_invisible_to_other_doctor(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        alice = await sign_in(client, "doctor_a")
        bob = await sign_in(client, "doctor_b")
        created = await client.post("/api/v1/patients",
                                   json={"name": "张三"}, headers=alice)
        pid = created.json()["patient"]["id"]

        patched = await client.patch(f"/api/v1/patients/{pid}",
                                     json={"phone": "1"}, headers=bob)
        bob_list = await client.get("/api/v1/patients", headers=bob)

    assert patched.status_code == 404
    assert patched.json()["error"]["code"] == "patient_not_found"
    assert bob_list.json()["patients"] == []
    container.close()


@pytest.mark.anyio
async def test_empty_name_rejected(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.post("/api/v1/patients",
                                     json={"name": "   "}, headers=headers)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_patient"
    container.close()


@pytest.mark.anyio
async def test_patch_is_partial(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        pid = (await client.post("/api/v1/patients", json={
            "name": "张三", "phone": "139"}, headers=headers)).json()["patient"]["id"]
        response = await client.patch(f"/api/v1/patients/{pid}",
                                      json={"phone": "138"}, headers=headers)

    body = response.json()["patient"]
    assert body["phone"] == "138" and body["name"] == "张三"
    container.close()
