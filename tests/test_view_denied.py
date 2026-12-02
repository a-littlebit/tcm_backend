"""面板视图透出 denied 证据的状态、原话与理由。"""
from tcm_agent.state import initial_state
from tcm_agent.view import from_state
from tcm_inference.domain.evidence import Evidence


def test_denied_evidence_view_carries_reason(fake_deps):
    state = initial_state("s1")
    state["inference"] = state["inference"].with_evidence(Evidence(
        atom_id="L1-S001", source="agent", status="denied_by_agent",
        confidence=1.0, raw="没有胃胀", reason="患者否认"))

    view = from_state(state, fake_deps)

    assert len(view.evidence) == 1
    row = view.evidence[0]
    assert row.status == "denied_by_agent"
    assert row.raw == "没有胃胀"
    assert row.reason == "患者否认"


def test_followup_atom_ids_exclude_denied(fake_deps):
    """追问视图不能把已否认的原子再递给 Agent。"""
    from tcm_agent.view import FollowupView  # noqa: F401  确保导入路径可用
    from tcm_inference.domain.result import Candidate, DiagnosisSnapshot, EvidenceItem
    from tcm_inference.steps.base import FollowupRequest

    cand = Candidate(
        syndrome_id="S-01", name="测试证", tier="suspected",
        m=1, s=1, need=1,
        evidence=[EvidenceItem(
            kind="primary", text="胃脘隐痛或胃痛", satisfied=False,
            matched_atoms=["L1-S001", "L1-S002"],
        )],
    )
    state = initial_state("s1")
    inference = state["inference"].with_evidence(Evidence(
        atom_id="L1-S001", source="agent", status="denied_by_agent",
        confidence=1.0, reason="患者否认"))
    inference = inference.model_copy(update={
        "diagnosis": DiagnosisSnapshot(candidates=[cand]),
        "followup": FollowupRequest(questions=("胃脘隐痛或胃痛",), round=1),
    })
    state["inference"] = inference

    view = from_state(state, fake_deps)

    assert view.followup.questions[0]["atom_ids"] == ["L1-S002"]
