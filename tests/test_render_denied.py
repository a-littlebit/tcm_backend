"""render_context 的否认段：名字取词表、原话/理由取证据、空则不输出。"""
from tcm_agent.prompts import render_context
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.result import FollowupRequest
from tcm_inference.domain.state import InferenceState, Stage


def _denied_state() -> InferenceState:
    state = InferenceState(session_id="t")
    return state.with_evidence(Evidence(
        atom_id="L1-S001", source="agent", status="denied_by_agent",
        confidence=1.0, raw="没有胃胀", reason="患者否认"))


def test_render_context_shows_denied_and_no_asked_history(fake_deps):
    text = render_context(_denied_state(), fake_deps)
    name = fake_deps.repo.atoms()["L1-S001"]["name"]
    assert "患者否认（不参与辨证）" in text
    assert name in text
    assert "已问过" not in text


def test_render_context_denied_line_is_verbatim(fake_deps):
    text = render_context(_denied_state(), fake_deps)
    name = fake_deps.repo.atoms()["L1-S001"]["name"]
    assert f"患者否认（不参与辨证）：{name}（没有胃胀/患者否认）" in text


def test_render_context_without_denied_is_silent(fake_deps):
    state = InferenceState(session_id="t").with_evidence(Evidence(
        atom_id="L1-S001", source="agent", confidence=1.0, raw="胃胀"))
    text = render_context(state, fake_deps)
    assert "患者否认（不参与辨证）" not in text


def test_render_context_no_asked_history_even_with_followup(fake_deps):
    state = _denied_state().model_copy(update={
        "stage": Stage.AWAITING_FOLLOWUP,
        "followup": FollowupRequest(questions=("胃胀吗？",)),
    })
    text = render_context(state, fake_deps)
    assert "【待确认问题】胃胀吗？" in text
    assert "患者否认（不参与辨证）" in text
    assert "已问过" not in text
