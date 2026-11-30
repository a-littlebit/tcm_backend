"""选方状态字段：默认值、不可变、持久化与快照透出。"""

import pytest

from tcm_agent.state import initial_state
from tcm_agent.view import from_state
from tcm_inference.domain.state import InferenceState, SelectedFormula


def test_selected_formula_defaults_to_none() -> None:
    assert InferenceState.new("s1").selected_formula is None


def test_selected_formula_is_frozen() -> None:
    selected = SelectedFormula(name="化肝煎", source="guideline", origin="primary")
    with pytest.raises(Exception):
        selected.name = "其他方"


def test_selected_formula_survives_model_roundtrip() -> None:
    selected = SelectedFormula(
        name="半夏泻心汤", source="guideline", origin="backup",
        composition=("半夏", "黄连"), dosage="水煎服",
    )
    state = InferenceState.new("s1").model_copy(update={"selected_formula": selected})

    restored = InferenceState.model_validate(state.model_dump())

    assert isinstance(restored.selected_formula, SelectedFormula)
    assert restored.selected_formula == selected


def test_selected_formula_is_exposed_in_snapshot(fake_deps) -> None:
    selected = SelectedFormula(
        name="半夏泻心汤", source="ancient", origin="ancient",
        composition=("半夏 10g",), usage="水煎服",
        disclaimer="原文剂量未校订，不可直接照用。",
    )
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(
        update={"selected_formula": selected}
    )

    view = from_state(state, fake_deps)

    assert view.selected_formula == selected
