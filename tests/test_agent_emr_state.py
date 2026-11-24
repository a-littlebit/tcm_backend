"""病历作为会话级字段：进状态、进快照。"""

from tcm_agent.emr import EmrDocument
from tcm_agent.state import STAGE_TOOLS, initial_state
from tcm_agent.view import from_state
from tcm_inference.domain.state import Stage


def _doc() -> EmrDocument:
    return EmrDocument(
        chief_complaint="胃脘隐痛",
        diagnosis="寒热错杂证",
        prescription="半夏泻心汤",
        version=1,
        generated_at="2026-11-24T21:00:00+08:00",
    )


def test_generate_emr_is_bound_at_formulated_only() -> None:
    assert "generate_emr" in STAGE_TOOLS[Stage.FORMULATED]
    assert "generate_emr" not in STAGE_TOOLS[Stage.DIAGNOSED]
    assert "generate_emr" not in STAGE_TOOLS[Stage.COMPLETED]


def test_initial_state_has_no_emr() -> None:
    assert initial_state("s1")["emr"] is None


def test_view_exposes_emr(fake_deps) -> None:
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(
        update={"stage": Stage.FORMULATED}
    )
    state["emr"] = _doc()

    view = from_state(state, fake_deps)

    assert view.emr is not None
    assert view.emr.prescription == "半夏泻心汤"


def test_view_without_emr_is_none(fake_deps) -> None:
    assert from_state(initial_state("s1"), fake_deps).emr is None
