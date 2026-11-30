"""render_context 的判据命中行：命中/缺失都用名称，空列表用「无」，无证据不输出。"""
from tcm_agent.prompts import render_context
from tcm_inference.domain.result import Candidate, DiagnosisSnapshot, EvidenceItem
from tcm_inference.domain.state import InferenceState, Stage


def _state(items: list[EvidenceItem]) -> InferenceState:
    top = Candidate(
        syndrome_id="S-01",
        name="寒热错杂",
        tier="suspected",
        score=0.6,
        m=1,
        s=0,
        t_ratio=0.0,
        evidence=items,
    )
    state = InferenceState(session_id="t", stage=Stage.DIAGNOSED)
    return state.model_copy(update={
        "diagnosis": DiagnosisSnapshot(candidates=[top]),
    })


def test_context_shows_hit_and_missing_items(fake_deps):
    text = render_context(_state([
        EvidenceItem(kind="primary", text="胃脘隐痛", satisfied=True,
                     satisfied_by=["L1-S001"]),
        EvidenceItem(kind="primary", text="喜温喜按", satisfied=False,
                     missing=["胸胁胀满"]),
        EvidenceItem(kind="secondary", text="口苦", satisfied=True,
                     satisfied_by=["L1-S003"]),
    ]), fake_deps)

    assert "判据命中：" in text
    assert "主症 胃脘隐痛 ✓（胃脘隐痛）" in text
    assert "主症 喜温喜按 ✗（缺：胸胁胀满）" in text
    assert "次症 口苦 ✓（口苦）" in text


def test_context_empty_lists_use_placeholder(fake_deps):
    text = render_context(_state([
        EvidenceItem(kind="secondary", text="无命中名", satisfied=True,
                     satisfied_by=[]),
        EvidenceItem(kind="secondary", text="无缺失名", satisfied=False,
                     missing=[]),
    ]), fake_deps)

    assert "次症 无命中名 ✓（无）" in text
    assert "次症 无缺失名 ✗（缺：无）" in text


def test_context_without_evidence_is_silent(fake_deps):
    text = render_context(_state([]), fake_deps)

    assert "判据命中" not in text
