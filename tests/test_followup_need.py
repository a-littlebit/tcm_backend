"""追问按 need 目标集生成：单目标缺口、多目标特异集、无特异项回退。"""

from __future__ import annotations

from tcm_inference.domain.result import Candidate, DiagnosisSnapshot, EvidenceItem
from tcm_inference.domain.state import InferenceState
from tcm_inference.steps.base import FollowupRequest
from tcm_inference.steps.followup import _questions_from_candidates, run


def _item(text: str, atom: str, kind: str = "secondary", satisfied: bool = False):
    return EvidenceItem(
        kind=kind, text=text, satisfied=satisfied, matched_atoms=[atom]
    )


def _cand(
    sid: str,
    *,
    m: int,
    s: int,
    need: int,
    evidence: list[EvidenceItem],
    tier: str = "suspected",
) -> Candidate:
    return Candidate(
        syndrome_id=sid,
        name=f"证{sid}",
        tier=tier,  # type: ignore[arg-type]
        m=m,
        s=s,
        need=need,
        evidence=evidence,
    )


def test_single_target_asks_exact_gap_primary_first():
    cand = _cand(
        "S-01", m=0, s=0, need=4,
        evidence=[
            _item("主一", "A1", "primary"),
            _item("主二", "A2", "primary"),
            _item("主三", "A3", "primary"),
            _item("次一", "B1"),
            _item("次二", "B2"),
            _item("次三", "B3"),
        ],
    )

    questions = _questions_from_candidates([cand])

    # 门槛 2/2：主症取 2 项、次症取 2 项，正好 need=4，不多问。
    assert questions == ["主一", "主二", "次一", "次二"]


def test_multiple_targets_use_specific_items():
    a = _cand(
        "S-01", m=2, s=1, need=1,
        evidence=[
            _item("主症已满足", "P1", "primary", satisfied=True),
            _item("甲独有", "X"),
            _item("共同项", "C"),
        ],
    )
    b = _cand(
        "S-02", m=1, s=2, need=1,
        evidence=[
            _item("主症已满足", "P2", "primary", satisfied=True),
            _item("乙独有", "Y", "primary"),
            _item("共同项", "C"),
        ],
    )

    questions = _questions_from_candidates(
        [a, b], coverage={"X": 1, "Y": 1, "C": 2}
    )

    assert "甲独有" in questions
    assert "乙独有" in questions
    assert "共同项" not in questions


def test_no_specific_items_falls_back_to_rarest_atom():
    a = _cand(
        "S-01", m=2, s=1, need=1,
        evidence=[
            _item("主症已满足", "P1", "primary", satisfied=True),
            _item("共同项", "COMMON"),
        ],
    )
    b = _cand(
        "S-02", m=2, s=1, need=1,
        evidence=[
            _item("主症已满足", "P2", "primary", satisfied=True),
            _item("共同项", "COMMON"),
        ],
    )

    questions = _questions_from_candidates([a, b])

    assert questions == ["共同项"]


def test_run_only_uses_min_need_targets():
    near = _cand(
        "S-01", m=2, s=1, need=1,
        evidence=[_item("近证缺口", "N1")],
    )
    far = _cand(
        "S-02", m=1, s=0, need=3,
        evidence=[_item("远证缺口", "F1", "primary")],
    )
    state = InferenceState(session_id="t").model_copy(
        update={"diagnosis": DiagnosisSnapshot(candidates=[far, near])}
    )

    out = run(state, object())  # type: ignore[arg-type]

    assert out.followup is not None
    assert list(out.followup.questions) == ["近证缺口"]


def test_composite_does_not_generate_questions():
    a = _cand("S-01", m=2, s=2, need=0, tier="confirmed", evidence=[])
    b = _cand("S-02", m=2, s=2, need=0, tier="confirmed", evidence=[])
    state = InferenceState(session_id="t").model_copy(
        update={"diagnosis": DiagnosisSnapshot(candidates=[a, b])}
    )

    out = run(state, object())  # type: ignore[arg-type]

    assert out.followup is not None
    assert out.followup.questions == ()


def test_each_target_contributes_one_question():
    """没有特异项的目标也要有机会：按目标各出一项，不能全局只取最稀有。"""
    a = _cand(
        "S-01", m=2, s=1, need=1,
        evidence=[
            _item("主症已满足", "P1", "primary", satisfied=True),
            _item("共同项", "C"),
        ],
    )
    b = _cand(
        "S-02", m=2, s=1, need=1,
        evidence=[
            _item("主症已满足", "P2", "primary", satisfied=True),
            _item("乙独有", "Y"),
            _item("共同项", "C"),
        ],
    )

    questions = _questions_from_candidates([a, b], coverage={"C": 2, "Y": 1})

    assert "共同项" in questions      # S-01 只有共享项，也要轮得到
    assert "乙独有" in questions      # S-02 的特异项优先


def test_targets_rotate_when_more_than_limit():
    """目标数超过每轮名额时按轮次轮转，不能固定从 id 最小的开始。"""
    a = _cand("S-01", m=2, s=1, need=1, evidence=[_item("甲项", "A")])
    b = _cand("S-02", m=2, s=1, need=1, evidence=[_item("乙项", "B")])
    c = _cand("S-03", m=2, s=1, need=1, evidence=[_item("丙项", "C")])
    state = InferenceState(session_id="t").model_copy(update={
        "diagnosis": DiagnosisSnapshot(candidates=[a, b, c]),
        "followup": FollowupRequest(questions=(), round=1),
    })

    out = run(state, object(), limit=1)  # type: ignore[arg-type]

    assert list(out.followup.questions) == ["乙项"]
