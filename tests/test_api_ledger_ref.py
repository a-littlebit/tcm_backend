"""原始 payload 的引用要在证据与快照里都可见。"""

from tcm_agent.state import initial_state
from tcm_agent.view import from_state
from tcm_inference.domain.evidence import Evidence


def test_evidence_carries_raw_payload_ref(fake_deps) -> None:
    evidence = Evidence(
        atom_id="L1-T001",
        source="tongue_model",
        confidence=0.9,
        raw_payload_ref="payload-1",
    )
    assert evidence.raw_payload_ref == "payload-1"

    state = initial_state("s1")
    state["inference"] = state["inference"].with_evidence(evidence)

    view = from_state(state, fake_deps)
    row = next(e for e in view.evidence if e.atom_id == "L1-T001")
    assert row.raw_payload_ref == "payload-1"
