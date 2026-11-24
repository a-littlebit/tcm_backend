import pytest

from tcm_api.app import create_app
from tcm_inference.domain.state import Stage

from api_support import make_client, make_container

SID = "demo-001"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def context(fake_deps, tmp_path):
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)
    yield container, app
    container.close()


@pytest.mark.anyio
async def test_patch_adds_doctor_evidence(context) -> None:
    container, app = context
    async with make_client(app) as client:
        response = await client.patch(
            f"/api/v1/sessions/{SID}/evidence",
            json={"add": [{"atom_id": "L1-S001", "raw": "胃里堵", "confidence": 0.9}]},
        )

    assert response.status_code == 200
    body = response.json()
    assert body["stage"] == "normalized"
    assert body["evidence"] == [{
        "atom_id": "L1-S001", "name": "胃脘隐痛", "source": "doctor",
        "confidence": 0.9, "raw": "胃里堵", "status": "active",
        "raw_payload_ref": None,
    }]


@pytest.mark.anyio
async def test_patch_remove_marks_removed_by_doctor(context) -> None:
    container, app = context
    async with make_client(app) as client:
        await client.patch(
            f"/api/v1/sessions/{SID}/evidence",
            json={"add": [{"atom_id": "L1-S001"}]},
        )
        response = await client.patch(
            f"/api/v1/sessions/{SID}/evidence",
            json={"remove": [{"atom_id": "L1-S001", "reason": "患者否认"}]},
        )

    row = response.json()["evidence"][0]
    assert row["status"] == "removed_by_doctor"
    assert row["confidence"] == 1.0


@pytest.mark.anyio
async def test_patch_rejects_unknown_atom(context) -> None:
    container, app = context
    async with make_client(app) as client:
        response = await client.patch(
            f"/api/v1/sessions/{SID}/evidence",
            json={"add": [{"atom_id": "L1-X-OTHER"}]},
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_atom"


@pytest.mark.anyio
async def test_patch_rejects_empty_change(context) -> None:
    container, app = context
    async with make_client(app) as client:
        response = await client.patch(f"/api/v1/sessions/{SID}/evidence", json={})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "empty_change"


@pytest.mark.anyio
async def test_patch_rejected_when_stage_locked(context) -> None:
    container, app = context
    session = container.store.get(SID)
    state = session.values()["inference"].model_copy(update={"stage": Stage.DIAGNOSED})
    container.store.graph.update_state(session.config, {"inference": state})

    async with make_client(app) as client:
        response = await client.patch(
            f"/api/v1/sessions/{SID}/evidence",
            json={"add": [{"atom_id": "L1-S001"}]},
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stage_not_editable"


@pytest.mark.anyio
async def test_patch_rejected_when_frozen(context) -> None:
    container, app = context
    session = container.store.get(SID)
    state = session.values()["inference"].model_copy(update={"stage": Stage.HALTED})
    container.store.graph.update_state(session.config, {"inference": state})

    async with make_client(app) as client:
        response = await client.patch(
            f"/api/v1/sessions/{SID}/evidence", json={"add": [{"atom_id": "L1-S001"}]}
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_frozen"
