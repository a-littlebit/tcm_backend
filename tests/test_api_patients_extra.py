"""患者列表增补 last_visit / last_scale_total，且能吃 null。"""

from __future__ import annotations

import pytest

from tests.api_support import make_app, make_client, make_container, new_session, sign_in


@pytest.mark.anyio
async def test_fields_are_null_for_new_patient(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        response = await client.post(
            "/api/v1/patients", json={"name": "李四"}, headers=headers
        )
        pid = response.json()["patient"]["id"]
        listed = await client.get("/api/v1/patients", headers=headers)
    item = listed.json()["patients"][0]
    assert item["id"] == pid
    assert item["last_visit"] is None
    assert item["last_scale_total"] is None
    assert item["visit_count"] == 0
    container.close()


@pytest.mark.anyio
async def test_fields_filled_after_visit_and_scale(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = (await client.post(
            "/api/v1/patients", json={"name": "张三"}, headers=headers
        )).json()["patient"]["id"]
        sid = await new_session(client, headers, patient_id=pid)
        await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": {str(i): 1 for i in range(1, 45)}}, headers=headers,
        )
        listed = await client.get("/api/v1/patients", headers=headers)
    item = listed.json()["patients"][0]
    assert item["last_visit"] is not None
    assert item["last_scale_total"] == 67
    assert item["visit_count"] == 1
    container.close()
