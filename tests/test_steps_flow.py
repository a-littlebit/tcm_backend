"""六步流程与证据失效联动。

只走内存 FakeRepo（tests/conftest.py），不读发布包、不联网。
"""

from __future__ import annotations

import pytest

from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import InferenceState, Stage
from tcm_inference.steps import ancient, diagnose, formulas, ingest
from tcm_inference.steps.base import StepNotReady

FULL_TEXT = "胃脘隐痛喜温喜按，口苦，食欲不振，大便溏薄，舌淡苔白，脉沉弱"
# 文本到原子的映射由 Agent 负责；流程测试直接给定原子集合。
FULL_ATOMS = ("L1-S001", "L1-S002", "L1-S003", "L1-S004", "L1-S005",
              "L1-T001", "L1-T002", "L1-T003")
# 单条主诉：只命中「胃脘隐痛」「喜温喜按」两个原子，不足以支撑出方。
SPARSE_ATOMS = ("L1-S001", "L1-S002")


def _with_atoms(state: InferenceState, atoms=FULL_ATOMS) -> InferenceState:
    for atom_id in atoms:
        state = state.with_evidence(
            Evidence(atom_id=atom_id, source="text", confidence=1.0)
        )
    return state


def _diagnosed(deps, atoms=FULL_ATOMS) -> InferenceState:
    s = ingest.text(InferenceState.new("s"), FULL_TEXT, deps)
    s = _with_atoms(s, atoms)
    return diagnose.run(s, deps)


def _formulated(deps, atoms=FULL_ATOMS) -> InferenceState:
    return formulas.run(_diagnosed(deps, atoms), deps)


def test_ingest_then_diagnose(fake_deps):
    s = ingest.text(InferenceState.new("s"), FULL_TEXT, fake_deps)
    assert s.text == FULL_TEXT

    s = _with_atoms(s, FULL_ATOMS)
    assert s.stage == Stage.NORMALIZED
    assert {"L1-S001", "L1-S002", "L1-T001"} <= set(s.evidence)
    assert all(e.source == "text" for e in s.evidence.values())

    s = diagnose.run(s, fake_deps)
    assert s.stage == Stage.DIAGNOSED
    assert s.diagnosis is not None and s.diagnosis.top is not None
    assert s.diagnosis.top.syndrome_id == "S-01"


def test_text_appends_across_rounds(fake_deps):
    s = ingest.text(InferenceState.new("s"), "胃脘隐痛", fake_deps)
    s = ingest.text(s, "喜温喜按", fake_deps)
    assert s.text == "胃脘隐痛\n喜温喜按"


def test_formulas_requires_diagnosis(fake_deps):
    with pytest.raises(StepNotReady) as info:
        formulas.run(InferenceState.new("s"), fake_deps)
    assert info.value.code == "no_diagnosis"


def test_sufficient_evidence_formulates(fake_deps):
    s = _formulated(fake_deps)
    assert s.stage == Stage.FORMULATED
    assert s.formulas is not None
    assert s.formulas.insufficient is False
    assert s.formulas.tier == "confirmed"
    assert s.formulas.primary and s.formulas.primary[0].name == "半夏泻心汤"
    assert s.followup is None


def test_evidence_change_invalidates_formulas(fake_deps):
    s = _formulated(fake_deps)
    assert s.stage == Stage.FORMULATED

    s2 = ingest.evidence(
        s,
        Evidence(atom_id="L1-S006", source="doctor", confidence=1.0),
        fake_deps,
    )
    assert s2.stage == Stage.NORMALIZED
    assert s2.formulas is None and s2.diagnosis is None and s2.followup is None
    assert s2.audit[-1].reason == "evidence_change"


def test_insufficient_gate_blocks_formula(fake_deps):
    s = _formulated(fake_deps, SPARSE_ATOMS)
    assert s.stage == Stage.AWAITING_FOLLOWUP
    assert s.formulas is not None
    assert s.formulas.insufficient is True
    assert s.formulas.primary == ()
    assert s.followup is not None and s.followup.questions
    assert "insufficient_evidence" in s.formulas.warnings[0]


def test_ancient_none_only_audits_skipped(fake_deps):
    s = _formulated(fake_deps)
    before = s.formulas

    s2 = ancient.run(s, fake_deps)
    assert s2.ancient is None
    assert s2.formulas == before
    assert s2.stage == s.stage
    assert s2.audit[-1].step == "ancient"
    assert s2.audit[-1].reason == "skipped"
