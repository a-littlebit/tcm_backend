"""全被否认的判据项不再问；部分否认仍问；问过未答的下一轮仍可问（A12 不修）。"""
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.result import Candidate, DiagnosisSnapshot, EvidenceItem
from tcm_inference.domain.state import InferenceState
from tcm_inference.steps.followup import _questions_from_candidates, run

QUESTION = "胃胀吗？"


def _candidate(matched: list[str]) -> Candidate:
    return Candidate(
        syndrome_id="S-01",
        name="寒热错杂",
        tier="suspected",
        score=0.5,
        m=1,
        s=0,
        t_ratio=0.0,
        evidence=[EvidenceItem(
            kind="primary", text=QUESTION, satisfied=False, matched_atoms=matched
        )],
    )


def test_all_denied_is_skipped():
    q = _questions_from_candidates([_candidate(["L1-S001", "L1-S002"])],
                                   unavailable={"L1-S001", "L1-S002"})
    assert QUESTION not in q


def test_partial_denied_keeps_question():
    q = _questions_from_candidates([_candidate(["L1-S001", "L1-S002"])],
                                   unavailable={"L1-S001"})
    assert QUESTION in q


def test_asked_but_unanswered_can_be_asked_again():
    # asked 只看上一轮是刻意行为，确保没有偷偷引入 asked_history（A12 不修）
    q = _questions_from_candidates([_candidate(["L1-S001"])], asked=set())
    assert QUESTION in q


def test_removed_atom_is_also_unavailable():
    """撤回（removed_*）与否认同义：只剩它时不再问。"""
    q = _questions_from_candidates(
        [_candidate(["L1-S001"])], unavailable={"L1-S001"}
    )
    assert QUESTION not in q


def test_run_passes_denied_from_state(fake_deps):
    """run() 必须把 state.evidence 里的 denied 原子传进候选过滤。"""
    state = InferenceState(session_id="t")
    for atom_id in ("L1-S001", "L1-S002"):
        state = state.with_evidence(Evidence(
            atom_id=atom_id, source="agent", status="denied_by_agent",
            confidence=1.0, raw="没有胃胀", reason="患者否认"))
    state = state.model_copy(update={
        "diagnosis": DiagnosisSnapshot(
            candidates=[_candidate(["L1-S001", "L1-S002"])]),
    })
    out = run(state, fake_deps)
    assert QUESTION not in out.followup.questions
