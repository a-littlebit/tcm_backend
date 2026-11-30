"""``generate_emr``：确定性拼装、阶段前置、幂等覆盖。"""

from langchain_core.messages import HumanMessage

from tcm_agent.state import initial_state
from tcm_agent.tools.base import run_tool
from tcm_agent.tools.emr import build
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.result import (
    Candidate,
    DiagnosisSnapshot,
    FormulaItem,
    Result,
)
from tcm_inference.domain.state import SelectedFormula, Stage


def _state(*, stage=Stage.FORMULATED, with_formula=True):
    state = initial_state("s1")
    inference = state["inference"].model_copy(update={
        "stage": stage,
        "evidence": {
            "L1-S001": Evidence(
                atom_id="L1-S001", source="agent", confidence=1.0,
                raw="胃隐隐作痛",
            ),
            "L1-T001": Evidence(
                atom_id="L1-T001", source="tongue_model", confidence=0.9,
            ),
        },
    })
    candidate = Candidate(
        syndrome_id="S-01", name="寒热错杂", tier="confirmed",
        score=1.0, m=2, s=2, t_ratio=0.0,
    )
    inference = inference.model_copy(
        update={"diagnosis": DiagnosisSnapshot(candidates=[candidate], top=candidate)}
    )
    # 医生选方是 generate_emr 的前置条件；with_formula=False 用来单测「尚未出方」，
    # 因此选方始终给出，只把出方结果撤掉。
    inference = inference.model_copy(update={"selected_formula": SelectedFormula(
        name="半夏泻心汤", source="guideline", origin="primary",
        composition=("半夏", "干姜", "黄连"), dosage="每日1剂，水煎分服",
    )})
    if with_formula:
        inference = inference.model_copy(update={"formulas": Result(
            tier="confirmed", syndrome="寒热错杂", syndrome_id="S-01",
            primary=(FormulaItem(
                name="半夏泻心汤", composition=("半夏", "干姜", "黄连"),
                dosage="每日1剂，水煎分服", course="4周",
                evidence_level="Ⅲ级", strength="强推荐",
            ),),
            warnings=("妊娠慎用",),
        )})
    state["inference"] = inference
    state["messages"] = [HumanMessage("胃隐隐作痛，按着舒服")]
    state["version"] = 3
    return state


def test_generates_document_from_state(fake_deps) -> None:
    spec = build(fake_deps)
    outcome = spec.handler(_state(), spec.args_model())

    assert outcome.ok is True
    doc = outcome.update["emr"]
    assert doc.chief_complaint == "胃隐隐作痛，按着舒服"
    assert doc.diagnosis.startswith("寒热错杂")
    assert "半夏泻心汤" in doc.prescription
    assert "半夏" in doc.prescription and "每日1剂" in doc.prescription
    assert "妊娠慎用" in doc.advice
    assert doc.generated_at
    assert outcome.update["version"] == 4


def test_present_illness_lists_evidence_by_axis(fake_deps) -> None:
    spec = build(fake_deps)
    doc = spec.handler(_state(), spec.args_model()).update["emr"]
    assert "胃脘隐痛" in doc.present_illness
    assert "舌淡" in doc.present_illness


def test_agent_supplied_complaint_wins(fake_deps) -> None:
    """主诉由 Agent 概括：给了就用给的，不再抄第一句话。"""
    spec = build(fake_deps)
    args = spec.args_model(chief_complaint="胃脘隐痛反复半年，加重 3 天")
    doc = spec.handler(_state(), args).update["emr"]

    assert doc.chief_complaint == "胃脘隐痛反复半年，加重 3 天"


def test_greeting_is_not_used_as_complaint(fake_deps) -> None:
    """首句是寒暄时不能落成主诉，退回用证据原子拼一句。"""
    state = _state()
    state["messages"] = [HumanMessage("你好")]
    spec = build(fake_deps)
    doc = spec.handler(state, spec.args_model()).update["emr"]

    assert doc.chief_complaint == "胃脘隐痛、舌淡"


def test_requires_formulated_stage(fake_deps) -> None:
    spec = build(fake_deps)
    outcome = run_tool(spec, _state(stage=Stage.DIAGNOSED), spec.args_model())

    assert outcome.ok is False
    assert "step_not_ready" in outcome.message


def test_requires_primary_formula(fake_deps) -> None:
    spec = build(fake_deps)
    outcome = run_tool(spec, _state(with_formula=False), spec.args_model())

    assert outcome.ok is False
    assert "step_not_ready" in outcome.message


def test_regeneration_bumps_version_and_clears_edited_at(fake_deps) -> None:
    spec = build(fake_deps)
    first = spec.handler(_state(), spec.args_model()).update["emr"]

    state = _state()
    state["emr"] = first.model_copy(update={
        "version": 1, "edited_at": "2026-11-24T21:05:00+00:00",
    })
    state["version"] = 4

    second = spec.handler(state, spec.args_model()).update["emr"]

    assert second.version == 2
    assert second.edited_at is None
    assert second.generated_at == first.generated_at
