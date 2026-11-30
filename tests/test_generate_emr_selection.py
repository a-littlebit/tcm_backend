"""generate_emr 读医生已选方：门禁、处方来源、典籍免责声明与上下文展示。"""

from __future__ import annotations

import json

import pytest

from tcm_agent.prompts import render_context
from tcm_agent.state import initial_state
from tcm_agent.tools.base import run_tool
from tcm_agent.tools.emr import build
from tcm_inference.domain.result import Candidate, DiagnosisSnapshot, FormulaItem, Result
from tcm_inference.domain.state import InferenceState, SelectedFormula, Stage

PRIMARY = "半夏泻心汤"
BACKUP = "理中汤"
ANCIENT = "化肝煎"
DISCLAIMER = "原文剂量未校订，不可直接照用。"


def _result(*, warnings: tuple[str, ...] = ("妊娠慎用",)) -> Result:
    return Result(
        tier="confirmed",
        syndrome="寒热错杂",
        syndrome_id="S-01",
        primary=(FormulaItem(
            name=PRIMARY, composition=("半夏", "黄连"),
            dosage="每日1剂，水煎分服", course="4周",
        ),),
        backup=(FormulaItem(
            name=BACKUP, composition=("人参", "干姜"),
            dosage="每日1剂，温服",
        ),),
        warnings=warnings,
    )


def _state(
    *,
    selected: SelectedFormula | None = None,
    stage: Stage = Stage.FORMULATED,
    result: Result | None = None,
):
    state = initial_state("s1")
    candidate = Candidate(
        syndrome_id="S-01", name="寒热错杂", tier="confirmed",
        score=1.0, m=2, s=2, t_ratio=0.0,
    )
    inference = state["inference"].model_copy(update={
        "stage": stage,
        "diagnosis": DiagnosisSnapshot(candidates=[candidate], top=candidate),
        "formulas": result or _result(),
        "selected_formula": selected,
    })
    state["inference"] = inference
    return state


def _selected_guideline() -> SelectedFormula:
    return SelectedFormula(
        name=BACKUP, source="guideline", origin="backup",
        composition=("人参", "干姜"), dosage="每日1剂，温服", usage="饭后服",
    )


def _selected_ancient() -> SelectedFormula:
    return SelectedFormula(
        name=ANCIENT, source="ancient", origin="ancient",
        composition=("青皮 10g",), usage="水煎服", disclaimer=DISCLAIMER,
    )


def test_generate_emr_requires_selection(fake_deps) -> None:
    """FORMULATED 但没选方：拒绝执行，错误码给模型与前端识别。"""
    spec = build(fake_deps)
    outcome = run_tool(
        spec, _state(), spec.args_model(chief_complaint="胃脘隐痛反复半年")
    )

    assert outcome.ok is False
    payload = json.loads(outcome.message)
    assert payload["error"] == "no_formula_selected"
    assert payload["reason"] == "请先在方剂面板选一首方再生成病历"


def test_prescription_uses_selected_formula(fake_deps) -> None:
    """处方取医生选中的 backup，不取 primary[0]。"""
    spec = build(fake_deps)
    doc = spec.handler(
        _state(selected=_selected_guideline()),
        spec.args_model(chief_complaint="胃脘隐痛反复半年"),
    ).update["emr"]

    assert BACKUP in doc.prescription
    assert "人参" in doc.prescription and "干姜" in doc.prescription
    assert "每日1剂，温服" in doc.prescription and "饭后服" in doc.prescription
    assert PRIMARY not in doc.prescription
    assert "半夏" not in doc.prescription
    assert DISCLAIMER not in doc.advice


def test_ancient_disclaimer_in_advice(fake_deps) -> None:
    """典籍方免责声明进医嘱；会话 warning 仍在。"""
    spec = build(fake_deps)
    doc = spec.handler(
        _state(selected=_selected_ancient()),
        spec.args_model(chief_complaint="胃脘隐痛反复半年"),
    ).update["emr"]

    assert DISCLAIMER in doc.advice
    assert "妊娠慎用" in doc.advice
    assert doc.advice.count(DISCLAIMER) == 1


def test_ancient_disclaimer_is_not_duplicated(fake_deps) -> None:
    """warning 里已有同一句话时不重复追加。"""
    spec = build(fake_deps)
    doc = spec.handler(
        _state(
            selected=_selected_ancient(),
            result=_result(warnings=("妊娠慎用", DISCLAIMER)),
        ),
        spec.args_model(chief_complaint="胃脘隐痛反复半年"),
    ).update["emr"]

    assert doc.advice.count(DISCLAIMER) == 1


@pytest.mark.parametrize("stage", [Stage.DIAGNOSED, Stage.FORMULATED, Stage.COMPLETED])
def test_render_context_shows_selected_formula(fake_deps, stage: Stage) -> None:
    selected = _selected_guideline()
    state = InferenceState.new("s1").model_copy(update={
        "stage": stage, "selected_formula": selected,
    })

    text = render_context(state, fake_deps)

    assert f"【已选方】{BACKUP}（guideline/backup）" in text


@pytest.mark.parametrize("stage", [Stage.NORMALIZED, Stage.FORMULATED])
def test_render_context_hides_absent_selection(fake_deps, stage: Stage) -> None:
    state = InferenceState.new("s1").model_copy(update={"stage": stage})

    text = render_context(state, fake_deps)

    assert "【已选方】" not in text
