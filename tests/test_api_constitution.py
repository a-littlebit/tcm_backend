"""体质接口：逐题推进、中途不落库、完成落库、越权。"""

from __future__ import annotations

import pytest

from tests.api_support import make_app, make_client, make_container, sign_in


async def _patient(client, headers) -> str:
    response = await client.post(
        "/api/v1/patients", json={"name": "张三"}, headers=headers
    )
    return response.json()["patient"]["id"]


@pytest.mark.anyio
async def test_step_by_step_to_conclusion(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        answers: dict[str, str] = {}
        seen = []
        for _ in range(20):
            response = await client.post(
                f"/api/v1/patients/{pid}/constitution/answer",
                json={"answers": answers}, headers=headers,
            )
            assert response.status_code == 200
            body = response.json()
            if body.get("done"):
                break
            key = body["question"]["key"]
            seen.append(key)
            # organic 答 yes 会直接出「疑似器质性疾病」，走不到核心题
            answers[key] = "no" if key == "organic" else "yes"
        else:
            raise AssertionError("20 步内没结束")

    assert seen[0] == "organic"
    assert "A" in seen
    assert body["result"]["conclusion"]
    container.close()


@pytest.mark.anyio
async def test_organic_yes_short_circuits(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        response = await client.post(
            f"/api/v1/patients/{pid}/constitution/answer",
            json={"answers": {"organic": "yes"}}, headers=headers,
        )
    assert response.json()["result"]["advice_key"] == "medical_referral"
    container.close()


@pytest.mark.anyio
async def test_no_row_written_midway(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        await client.post(
            f"/api/v1/patients/{pid}/constitution/answer",
            json={"answers": {"organic": "no", "A": "yes"}}, headers=headers,
        )
        listed = await client.get(
            f"/api/v1/patients/{pid}/constitution", headers=headers
        )
    assert listed.json()["assessments"] == []
    container.close()


@pytest.mark.anyio
async def test_completion_persists_and_lists(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    answers = {
        "organic": "no", "A": "no", "C": "yes", "F": "yes",
        "acc:sweat": "yes", "acc:sleep": "yes",
        "sleep": "yes", "mood": "yes",
    }
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        done = await client.post(
            f"/api/v1/patients/{pid}/constitution/answer",
            json={"answers": answers}, headers=headers,
        )
        listed = await client.get(
            f"/api/v1/patients/{pid}/constitution", headers=headers
        )
    assert done.json()["result"]["total_score"] == 6
    rows = listed.json()["assessments"]
    assert len(rows) == 1
    assert rows[0]["conclusion"] == "中度失调"
    assert rows[0]["subtype"] == "脾胃虚寒"
    container.close()


@pytest.mark.anyio
async def test_invalid_path_is_422(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        pid = await _patient(client, headers)
        response = await client.post(
            f"/api/v1/patients/{pid}/constitution/answer",
            json={"answers": {"organic": "no", "X": "yes"}}, headers=headers,
        )
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_path"
    container.close()


@pytest.mark.anyio
async def test_other_doctor_gets_404(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client, "doctor_a")
        pid = await _patient(client, headers)
        intruder = await sign_in(client, "doctor_b")
        response = await client.post(
            f"/api/v1/patients/{pid}/constitution/answer",
            json={"answers": {}}, headers=intruder,
        )
    assert response.status_code == 404
    container.close()
