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
