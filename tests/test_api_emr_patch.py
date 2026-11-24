"""PATCH /sessions/{id}/emr：局部更新、无病历 409、别人的会话 404。"""

import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container, new_session, sign_in


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def _seed_emr(container, session_id: str) -> None:
    """直接往 checkpoint 写一份病历，省掉跑一轮对话。"""
    from tcm_agent.emr import EmrDocument

    session = container.store.get(session_id)
    session._graph().update_state(session.config, {
        "inference": session.values()["inference"],
        "emr": EmrDocument(
            chief_complaint="胃痛",
            diagnosis="寒热错杂证",
            prescription="半夏泻心汤",
            generated_at="2026-11-24T21:00:00+00:00",
            version=1,
        ),
        "version": 1,
    })


@pytest.mark.anyio
async def test_patch_updates_only_given_fields(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_emr(container, sid)

        response = await client.patch(
            f"/api/v1/sessions/{sid}/emr",
            json={"advice": "饭后温服"}, headers=headers,
        )
        listed = (await client.get("/api/v1/sessions", headers=headers)).json()

    assert response.status_code == 200
    emr = response.json()["emr"]
    assert emr["advice"] == "饭后温服"
    assert emr["prescription"] == "半夏泻心汤"
    assert emr["edited_at"] is not None
    assert listed["sessions"][0]["has_emr"] is True
    container.close()


@pytest.mark.anyio
async def test_patch_without_emr_is_409(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        response = await client.patch(f"/api/v1/sessions/{sid}/emr",
                                      json={"advice": "x"}, headers=headers)

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "emr_not_generated"
    container.close()


@pytest.mark.anyio
async def test_patch_unknown_session_is_404(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.patch("/api/v1/sessions/nope/emr",
                                      json={"advice": "x"}, headers=headers)

    assert response.status_code == 404
    container.close()
