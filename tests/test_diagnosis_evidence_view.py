"""首选证型的逐条判据命中透出到 SessionView.diagnosis.evidence。"""
from tcm_agent.state import initial_state
from tcm_agent.view import from_state
from tcm_inference.domain.result import Candidate, DiagnosisSnapshot, EvidenceItem


def _candidate(items: list[EvidenceItem], tier: str = "suspected") -> Candidate:
    return Candidate(
        syndrome_id="S-01",
        name="寒热错杂",
        tier=tier,  # type: ignore[arg-type]
        score=0.6,
        m=1,
        s=0,
        t_ratio=0.0,
        evidence=items,
    )


def _state_with_top_evidence(items: list[EvidenceItem]):
    state = initial_state("s1")
    snap = DiagnosisSnapshot(candidates=[_candidate(items)])
    state["inference"] = state["inference"].model_copy(update={"diagnosis": snap})
    return state


def test_evidence_hits_use_atom_names(fake_deps):
    state = _state_with_top_evidence([
        EvidenceItem(
            kind="primary", text="胃脘隐痛", satisfied=True,
            satisfied_by=["L1-S001"], matched_atoms=["L1-S001", "L1-S004"],
        )
    ])

    row = from_state(state, fake_deps).diagnosis.evidence[0]

    assert row["hit_names"] == ["胃脘隐痛"]  # 不是 L1-S001
    assert "matched_atoms" not in row


def test_evidence_unsatisfied_keeps_missing_verbatim(fake_deps):
    state = _state_with_top_evidence([
        EvidenceItem(
            kind="secondary", text="食欲不振", satisfied=False,
            satisfied_by=[], missing=["食欲不振"],
            matched_atoms=["L1-S004"],
        )
    ])

    row = from_state(state, fake_deps).diagnosis.evidence[0]

    assert row["kind"] == "secondary"
    assert row["text"] == "食欲不振"
    assert row["satisfied"] is False
    assert row["missing"] == ["食欲不振"]
    assert row["hit_names"] == []
    assert "matched_atoms" not in row


def test_evidence_empty_without_top(fake_deps):
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(
        update={"diagnosis": DiagnosisSnapshot(candidates=[])}
    )

    assert from_state(state, fake_deps).diagnosis.evidence == []


def test_evidence_unknown_atom_id_is_kept(fake_deps):
    state = _state_with_top_evidence([
        EvidenceItem(
            kind="primary", text="库外判据", satisfied=True,
            satisfied_by=["L9-X999"],
        )
    ])

    row = from_state(state, fake_deps).diagnosis.evidence[0]

    assert row["hit_names"] == ["L9-X999"]
