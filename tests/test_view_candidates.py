"""候选行携带主/次症命中数与已命中判据，供医生横向比较。"""
from tcm_agent.state import initial_state
from tcm_agent.view import from_state
from tcm_inference.domain.result import Candidate, DiagnosisSnapshot, EvidenceItem


def test_candidates_carry_hit_counts_and_satisfied_items(fake_deps):
    cand = Candidate(
        syndrome_id="S-04", name="脾胃湿热证", tier="suspected",
        m=1, s=2, need=1, min_primary=2, min_secondary=2,
        evidence=[
            EvidenceItem(kind="primary", text="口干或口苦", satisfied=True,
                         matched_atoms=["L1-S016"]),
            EvidenceItem(kind="secondary", text="纳呆", satisfied=True,
                         matched_atoms=["L1-S008"]),
            EvidenceItem(kind="secondary", text="恶心或呕吐", satisfied=True,
                         matched_atoms=["L1-S011"]),
            EvidenceItem(kind="tongue", text="舌红", satisfied=True,
                         matched_atoms=["L1-T002"]),
        ],
    )
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(
        update={"diagnosis": DiagnosisSnapshot(candidates=[cand])}
    )

    row = from_state(state, fake_deps).diagnosis.candidates[0]

    assert (row["m"], row["s"]) == (1, 2)
    assert (row["min_primary"], row["min_secondary"]) == (2, 2)
    assert row["hits"] == ["口干或口苦", "纳呆", "恶心或呕吐"]
    assert "atom_id" not in repr(row)
