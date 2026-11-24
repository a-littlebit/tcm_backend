"""会话层写入口：医生改证据要跑红旗、清下游、版本 +1，并拒绝非法时机。"""

import asyncio

import pytest

from tcm_agent.session import SessionStore, SessionWriteRejected
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import Stage


def _store(fake_deps) -> SessionStore:
    return SessionStore(fake_deps, llm=None)


def test_apply_evidence_adds_and_bumps_version(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")

    async def run():
        return await session.apply_evidence(
            add=[Evidence(atom_id="L1-S001", source="doctor", confidence=1.0, raw="胃里堵")]
        )

    view = asyncio.run(run())
    assert view.stage == Stage.NORMALIZED.value
    assert view.version == 1
    assert [(e.atom_id, e.source) for e in view.evidence] == [("L1-S001", "doctor")]
    store.close()


def test_apply_evidence_removes_with_doctor_status(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")

    async def run():
        await session.apply_evidence(
            add=[Evidence(atom_id="L1-S001", source="agent", confidence=1.0)]
        )
        return await session.apply_evidence(remove=["L1-S001"])

    view = asyncio.run(run())
    row = next(e for e in view.evidence if e.atom_id == "L1-S001")
    assert row.status == "removed_by_doctor"
    assert row.confidence == 1.0          # 原值留痕
    assert session.values()["inference"].active_ids() == set()
    store.close()


def test_apply_evidence_rejected_when_frozen(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")
    state = session.values()["inference"].model_copy(update={"stage": Stage.HALTED})
    store.graph.update_state(session.config, {"inference": state})

    with pytest.raises(SessionWriteRejected) as info:
        asyncio.run(session.apply_evidence(
            add=[Evidence(atom_id="L1-S001", source="doctor", confidence=1.0)]
        ))
    assert info.value.code == "session_frozen"
    store.close()


def test_apply_evidence_rejected_when_stage_locked(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")
    state = session.values()["inference"].model_copy(update={"stage": Stage.DIAGNOSED})
    store.graph.update_state(session.config, {"inference": state})

    with pytest.raises(SessionWriteRejected) as info:
        asyncio.run(session.apply_evidence(
            add=[Evidence(atom_id="L1-S001", source="doctor", confidence=1.0)]
        ))
    assert info.value.code == "stage_not_editable"
    store.close()


def test_apply_modality_writes_ref_and_overrides(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")

    async def run():
        await session.apply_evidence(add=[Evidence(
            atom_id="L1-T001", source="tongue_model", confidence=0.8)])
        return await session.apply_modality(
            [Evidence(atom_id="L1-T001", source="doctor", confidence=0.95,
                      corrected_from="tongue_model")],
            raw_payload_ref="payload-1",
        )

    view = asyncio.run(run())
    row = next(e for e in view.evidence if e.atom_id == "L1-T001")
    assert row.source == "doctor"
    assert row.confidence == 0.95          # 医生修正覆盖模型值
    assert row.raw_payload_ref == "payload-1"
    assert row.status == "active"
    store.close()
