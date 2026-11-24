"""量表接口：提交、覆盖、守卫、越权。"""

from __future__ import annotations

import pytest

from tests.api_support import (
    make_app, make_client, make_container, new_session, sign_in,
)


def _answers(value: int = 1) -> dict[str, int]:
    return {str(i): value for i in range(1, 45)}


async def _patient(client, headers) -> str:
    response = await client.post(
        "/api/v1/patients", json={"name": "张三"}, headers=headers
    )
    return response.json()["patient"]["id"]


@pytest.mark.anyio
async def test_submit_returns_backend_scores(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        response = await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": _answers(0)}, headers=headers,
        )
    assert response.status_code == 201
    scale = response.json()["scale"]
    assert scale["scores"]["total"] == 100
    assert scale["scale_version"] == "2026.11.25"
    assert scale["session_id"] == sid
    container.close()


@pytest.mark.anyio
async def test_client_supplied_score_is_ignored(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        response = await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": _answers(3), "scores": {"total": 99}}, headers=headers,
        )
    assert response.json()["scale"]["scores"]["total"] == 0
    container.close()


@pytest.mark.anyio
async def test_resubmit_overwrites_and_keeps_created_at(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        first = (await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": _answers(3)}, headers=headers,
        )).json()["scale"]
        second = (await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": _answers(0)}, headers=headers,
        )).json()["scale"]
    assert first["id"] == second["id"]
    assert second["scores"]["total"] == 100
    assert first["created_at"] == second["created_at"]
    container.close()


@pytest.mark.anyio
async def test_missing_answers_are_reported(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        response = await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": {"1": 1}}, headers=headers,
        )
    assert response.status_code == 422
    body = response.json()["error"]
    assert body["code"] == "invalid_answers"
    assert len(body["detail"]["missing"]) == 43
    container.close()


@pytest.mark.anyio
async def test_out_of_range_value_is_rejected(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        answers = _answers(1)
        answers["5"] = 9
        response = await client.post(
            f"/api/v1/sessions/{sid}/scale", json={"answers": answers},
            headers=headers,
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_answers"
    container.close()


@pytest.mark.anyio
async def test_session_without_patient_is_rejected(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": _answers(1)}, headers=headers,
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "patient_required"
    container.close()


@pytest.mark.anyio
async def test_get_returns_null_before_submission(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        response = await client.get(f"/api/v1/sessions/{sid}/scale", headers=headers)
    assert response.status_code == 200
    assert response.json()["scale"] is None
    container.close()


@pytest.mark.anyio
async def test_other_doctor_gets_404(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client, "doctor_a")
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        intruder = await sign_in(client, "doctor_b")
        response = await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": _answers(1)}, headers=intruder,
        )
    assert response.status_code == 404
    container.close()


@pytest.mark.anyio
async def test_completed_session_accepts_scale(fake_deps, tmp_path) -> None:
    """冻结会话仍可补记量表——冻结规则的第二个例外。"""
    from tcm_inference.domain.state import Stage

    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        sid = await new_session(client, headers, patient_id=pid)
        session = container.store.get(sid)
        values = session.values()
        values["inference"] = values["inference"].model_copy(
            update={"stage": Stage.COMPLETED}
        )
        session._graph().update_state(
            session.config, {"inference": values["inference"]}
        )
        response = await client.post(
            f"/api/v1/sessions/{sid}/scale",
            json={"answers": _answers(2)}, headers=headers,
        )
    assert response.status_code == 201
    container.close()


@pytest.mark.anyio
async def test_definition_endpoint(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        await sign_in(client)
        response = await client.get("/api/v1/scales/effectiveness")
    assert response.status_code == 200
    assert len(response.json()["questions"]) == 44
    assert response.json()["questions"][0]["options"][0]["label"] == "精力充沛"
    container.close()
