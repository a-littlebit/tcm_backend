"""时间轴：多就诊聚合、舌象 diff 口径、truncated、越权。"""

from __future__ import annotations

import pytest

from tests.api_support import make_app, make_client, make_container, new_session, sign_in


async def _patient(client, headers) -> str:
    response = await client.post(
        "/api/v1/patients", json={"name": "张三", "gender": "男", "age": 42},
        headers=headers,
    )
    return response.json()["patient"]["id"]


async def _add_tongue(client, headers, sid: str, atom_id: str) -> None:
    await client.patch(
        f"/api/v1/sessions/{sid}/evidence",
        json={"add": [{"atom_id": atom_id}]}, headers=headers,
    )


@pytest.mark.anyio
async def test_timeline_empty_patient(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        response = await client.get(f"/api/v1/patients/{pid}/timeline", headers=headers)
    body = response.json()
    assert body["patient"]["name"] == "张三"
    assert body["visits"] == []
    assert body["trends"] == {"scale": [], "pulse": [], "tongue": []}
    assert body["tongue_current"] == []
    assert body["constitution"] == {"latest": None, "count": 0}
    assert body["truncated"] is False
    container.close()


@pytest.mark.anyio
async def test_visits_aggregate_checkpoint_and_scale(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        await _add_tongue(client, headers, sid, "L1-T001")
        await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": {str(i): 1 for i in range(1, 45)}}, headers=headers,
        )
        response = await client.get(f"/api/v1/patients/{pid}/timeline", headers=headers)

    visits = response.json()["visits"]
    assert len(visits) == 1
    assert visits[0]["session_id"] == sid
    assert visits[0]["tongue_atoms"] == ["L1-T001"]
    assert visits[0]["scale"]["total"] == 67
    assert visits[0]["has_emr"] is False
    assert response.json()["trends"]["scale"][0]["total"] == 67
    container.close()


@pytest.mark.anyio
async def test_tongue_diff_first_visit_has_empty_removed(fake_deps, tmp_path) -> None:
    """首诊不装作有「变化」：removed 恒空，added 是全集。"""
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        s1 = await new_session(client, headers, patient_id=pid, title="第一次")
        await _add_tongue(client, headers, s1, "L1-T001")
        s2 = await new_session(client, headers, patient_id=pid, title="第二次")
        await _add_tongue(client, headers, s2, "L1-T002")
        response = await client.get(f"/api/v1/patients/{pid}/timeline", headers=headers)

    trends = response.json()["trends"]["tongue"]
    assert len(trends) == 2
    assert trends[0]["added"] == ["L1-T001"]
    assert trends[0]["removed"] == []
    assert trends[1]["added"] == ["L1-T002"]
    assert trends[1]["removed"] == ["L1-T001"]
    assert response.json()["tongue_current"] == ["L1-T002"]
    container.close()


@pytest.mark.anyio
async def test_visits_without_tongue_not_in_tongue_trend(fake_deps, tmp_path) -> None:
    """没有舌象原子的就诊不进 trends.tongue，否则曲线上多出假「清空」。"""
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        await new_session(client, headers, patient_id=pid)
        response = await client.get(f"/api/v1/patients/{pid}/timeline", headers=headers)
    assert len(response.json()["visits"]) == 1
    assert response.json()["trends"]["tongue"] == []
    container.close()


@pytest.mark.anyio
async def test_trends_are_chronological_visits_reverse(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        for i in range(3):
            await new_session(client, headers, patient_id=pid, title=f"第{i}次")
        response = await client.get(f"/api/v1/patients/{pid}/timeline", headers=headers)
    visits = response.json()["visits"]
    assert [v["title"] for v in visits] == ["第2次", "第1次", "第0次"]
    container.close()


@pytest.mark.anyio
async def test_truncated_flag(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        await new_session(client, headers, patient_id=pid)
        await new_session(client, headers, patient_id=pid)
        response = await client.get(
            f"/api/v1/patients/{pid}/timeline?limit=1", headers=headers
        )
    assert response.json()["truncated"] is True
    assert len(response.json()["visits"]) == 1
    container.close()


@pytest.mark.anyio
async def test_invalid_limit_is_422(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        response = await client.get(
            f"/api/v1/patients/{pid}/timeline?limit=999", headers=headers
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_limit"
    container.close()


@pytest.mark.anyio
async def test_other_doctor_gets_404(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client, "doctor_a")
        pid = await _patient(client, headers)
        intruder = await sign_in(client, "doctor_b")
        response = await client.get(
            f"/api/v1/patients/{pid}/timeline", headers=intruder
        )
    assert response.status_code == 404
    container.close()
