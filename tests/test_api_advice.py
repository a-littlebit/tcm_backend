"""调方建议端点契约。"""

from __future__ import annotations

import pytest

from tests.api_support import make_app, make_client, make_container, new_session, sign_in


@pytest.mark.anyio
async def test_advice_returns_empty_before_formulated(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        response = await client.get(f"/api/v1/sessions/{sid}/advice", headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "formula": None, "adjustments": [], "skipped": [],
        "verdict": None, "cautions": [],
    }
    container.close()


@pytest.mark.anyio
async def test_other_doctor_gets_404(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    async with make_client(make_app(container)) as client:
        headers = await sign_in(client, "doctor_a")
        sid = await new_session(client, headers)
        intruder = await sign_in(client, "doctor_b")
        response = await client.get(f"/api/v1/sessions/{sid}/advice", headers=intruder)
    assert response.status_code == 404
    container.close()
