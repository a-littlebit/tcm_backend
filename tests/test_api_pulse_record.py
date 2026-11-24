"""脉象记录：只有 report 分支写表；平脉也写；atoms 分支不写。"""

from __future__ import annotations

import pytest

from tests.api_support import make_app, make_client, make_container, new_session, sign_in

REPORT = {
    "heartrate": 70, "hand_type": "单手", "summary": "弦",
    "hand_left": {"summary": "弦", "cun": "弦", "guan": "平", "chi": "软,细"},
    "hand_right": {"summary": "弦", "cun": "弦", "guan": "平", "chi": "无"},
}


async def _patient(client, headers) -> str:
    response = await client.post(
        "/api/v1/patients", json={"name": "张三"}, headers=headers
    )
    return response.json()["patient"]["id"]


@pytest.mark.anyio
async def test_report_creates_record(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        await client.post(
            f"/api/v1/sessions/{sid}/modality",
            json={"kind": "pulse", "report": REPORT}, headers=headers,
        )
        listed = await client.get(
            f"/api/v1/patients/{pid}/pulse-records", headers=headers
        )
    records = listed.json()["records"]
    assert len(records) == 1
    assert records[0]["summary"] == "弦"
    assert records[0]["atom_ids"] == ["L1-P001"]
    assert records[0]["hand_left"]["chi"] == "软,细"
    assert records[0]["session_id"] == sid
    container.close()


@pytest.mark.anyio
async def test_normal_pulse_still_creates_record(fake_deps, tmp_path) -> None:
    """平脉映射为空集，但确实测了一次，要有记录。"""
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        await client.post(
            f"/api/v1/sessions/{sid}/modality",
            json={"kind": "pulse", "report": {**REPORT, "summary": "平"}},
            headers=headers,
        )
        listed = await client.get(
            f"/api/v1/patients/{pid}/pulse-records", headers=headers
        )
    records = listed.json()["records"]
    assert len(records) == 1
    assert records[0]["atom_ids"] == []
    container.close()


@pytest.mark.anyio
async def test_manual_atoms_do_not_create_record(fake_deps, tmp_path) -> None:
    """医生勾原子不是一次测量，不该出现在脉象历史里。"""
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        await client.post(
            f"/api/v1/sessions/{sid}/modality",
            json={"kind": "pulse", "payload": {"atoms": [{"atom_id": "L1-P001"}]}},
            headers=headers,
        )
        listed = await client.get(
            f"/api/v1/patients/{pid}/pulse-records", headers=headers
        )
    assert listed.json()["records"] == []
    container.close()


@pytest.mark.anyio
async def test_date_filter_and_payload_ref(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        await client.post(
            f"/api/v1/sessions/{sid}/modality",
            json={"kind": "pulse", "report": REPORT}, headers=headers,
        )
        future = await client.get(
            f"/api/v1/patients/{pid}/pulse-records?from=2099-01-01", headers=headers
        )
        past = await client.get(
            f"/api/v1/patients/{pid}/pulse-records?to=2099-01-01", headers=headers
        )
    assert future.json()["records"] == []
    assert len(past.json()["records"]) == 1
    assert past.json()["records"][0]["payload_id"]
    container.close()
