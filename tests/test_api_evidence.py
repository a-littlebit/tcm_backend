import pytest

from tcm_api.app import create_app
from tcm_inference.domain.state import Stage

from api_support import make_client, make_container, new_session, sign_in


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def context(fake_deps, tmp_path):
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)
    yield container, app
    container.close()


def _force_stage(container, session_id: str, stage: Stage) -> None:
    """把会话推到指定阶段，测「阶段锁定」这类前置条件。"""
    session = container.store.get(session_id)
    state = session.values()["inference"].model_copy(update={"stage": stage})
    container.store.graph.update_state(session.config, {"inference": state})


@pytest.mark.anyio
async def test_patch_adds_doctor_evidence(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.patch(
            f"/api/v1/sessions/{session_id}/evidence",
            json={"add": [{"atom_id": "L1-S001", "raw": "胃里堵", "confidence": 0.9}]},
            headers=headers,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["stage"] == "normalized"
    assert body["evidence"] == [{
        "atom_id": "L1-S001", "name": "胃脘隐痛", "source": "doctor",
        "confidence": 0.9, "raw": "胃里堵", "status": "active",
        "reason": "", "raw_payload_ref": None,
    }]


@pytest.mark.anyio
async def test_patch_remove_marks_removed_by_doctor(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        await client.patch(
            f"/api/v1/sessions/{session_id}/evidence",
            json={"add": [{"atom_id": "L1-S001"}]},
            headers=headers,
        )
        response = await client.patch(
            f"/api/v1/sessions/{session_id}/evidence",
            json={"remove": [{"atom_id": "L1-S001", "reason": "患者否认"}]},
            headers=headers,
        )

    row = response.json()["evidence"][0]
    assert row["status"] == "removed_by_doctor"
    assert row["confidence"] == 1.0


@pytest.mark.anyio
async def test_patch_rejects_unknown_atom(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.patch(
            f"/api/v1/sessions/{session_id}/evidence",
            json={"add": [{"atom_id": "L1-X-OTHER"}]},
            headers=headers,
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_atom"


@pytest.mark.anyio
async def test_patch_rejects_empty_change(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.patch(
            f"/api/v1/sessions/{session_id}/evidence", json={}, headers=headers
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_change"


@pytest.mark.anyio
async def test_patch_rejected_when_stage_locked(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        _force_stage(container, session_id, Stage.DIAGNOSED)

        response = await client.patch(
            f"/api/v1/sessions/{session_id}/evidence",
            json={"add": [{"atom_id": "L1-S001"}]},
            headers=headers,
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stage_not_editable"


@pytest.mark.anyio
async def test_patch_rejected_when_frozen(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        _force_stage(container, session_id, Stage.HALTED)

        response = await client.patch(
            f"/api/v1/sessions/{session_id}/evidence",
            json={"add": [{"atom_id": "L1-S001"}]},
            headers=headers,
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_frozen"
