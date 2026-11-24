import json

import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container, new_session, sign_in

TONGUE = {
    "schema_version": "tongue_atoms.v1",
    "atoms": [
        {"atom_id": "L1-T001", "name": "舌淡", "confidence": 0.92},
        {"atom_id": "L1-T002", "name": "苔白", "confidence": 0.81},
    ],
    "status": {"L1-T001": "present", "L1-T002": "present"},
    "quality": {"level": "ok"},
    "model_versions": {"axes": "tongue-2026.11"},
    "elapsed_ms": 120,
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def context(fake_deps, tmp_path):
    container = make_container(fake_deps, tmp_path)
    yield container, create_app(container=container)
    container.close()


@pytest.mark.anyio
async def test_tongue_upload_stores_payload_and_evidence(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "tongue", "payload": TONGUE},
            headers=headers,
        )

    assert response.status_code == 200
    body = response.json()
    assert sorted(body["created_evidence"]) == ["L1-T001", "L1-T002"]
    rows = {e["atom_id"]: e for e in body["evidence"]}
    assert rows["L1-T001"]["source"] == "tongue_model"
    assert rows["L1-T001"]["raw_payload_ref"]

    stored = container.db.get_payload(rows["L1-T001"]["raw_payload_ref"])
    assert json.loads(stored)["schema_version"] == "tongue_atoms.v1"


@pytest.mark.anyio
async def test_duplicate_upload_reuses_payload_row(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        first = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "tongue", "payload": TONGUE},
            headers=headers,
        )
        second = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "tongue", "payload": TONGUE},
            headers=headers,
        )

    ref_a = {e["atom_id"]: e["raw_payload_ref"] for e in first.json()["evidence"]}
    ref_b = {e["atom_id"]: e["raw_payload_ref"] for e in second.json()["evidence"]}
    assert ref_a == ref_b


@pytest.mark.anyio
async def test_invalid_tongue_payload_rejected(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "tongue", "payload": {"schema_version": "v0"}},
            headers=headers,
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "contract_invalid"


@pytest.mark.anyio
async def test_pulse_atoms_accepted_and_doctor_correction(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={
                "kind": "pulse",
                "payload": {"atoms": [{"atom_id": "L1-P001", "confidence": 0.88}]},
                "source": "doctor",
                "corrected_from": "pulse_device",
            },
            headers=headers,
        )

    row = next(e for e in response.json()["evidence"] if e["atom_id"] == "L1-P001")
    assert row["source"] == "doctor"
    assert row["confidence"] == 0.88


@pytest.mark.anyio
async def test_bad_pulse_atom_rejected(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "pulse", "payload": {"atoms": [{"atom_id": "L1-S001"}]}},
            headers=headers,
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "contract_invalid"


REPORT = {
    "heartrate": 70, "hand_type": "单手", "summary": "弦",
    "hand_left": {"summary": "弦", "cun": "弦", "guan": "平", "chi": "软,细"},
    "hand_right": {"summary": "弦", "cun": "弦", "guan": "平", "chi": "无"},
    "qi": "气滞", "blood": "血好", "fluids": "津少", "humor": "液少",
    "url": "http://example.com/report",
}


@pytest.mark.anyio
async def test_pulse_report_maps_summary_to_atom(context) -> None:
    _, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "pulse", "report": REPORT}, headers=headers,
        )

    assert response.status_code == 200
    body = response.json()
    assert body["created_evidence"] == ["L1-P001"]
    assert body["unmapped"] == []


@pytest.mark.anyio
async def test_normal_pulse_creates_no_evidence(context) -> None:
    _, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "pulse", "report": {**REPORT, "summary": "平"}},
            headers=headers,
        )

    assert response.status_code == 200
    assert response.json()["created_evidence"] == []


@pytest.mark.anyio
async def test_unknown_pulse_label_is_reported_not_rejected(context) -> None:
    _, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/modality",
            json={"kind": "pulse", "report": {**REPORT, "summary": "结代"}},
            headers=headers,
        )

    body = response.json()
    assert body["created_evidence"] == []
    assert body["unmapped"] == ["结代"]
