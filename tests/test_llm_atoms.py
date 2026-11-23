"""结构化原子识别（全部 FakeChat，不联网）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import InferenceState
from tcm_inference.llm.atoms import AtomItem, AtomSelection, select_atoms
from tcm_inference.llm.chat import LLMUnavailable
from tcm_inference.steps import normalize

NAMES = ["胃脘痞满", "口苦", "嗳气", "反酸"]


class FakeChat:
    def __init__(self, result: AtomSelection | Exception) -> None:
        self.result = result
        self.calls: list[tuple[object, str, str]] = []

    def invoke(self, schema, system: str, user: str):
        self.calls.append((schema, system, user))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def test_select_atoms_returns_whitelisted_hits() -> None:
    chat = FakeChat(AtomSelection(atoms=[
        AtomItem(name="胃脘痞满", confidence=0.93),
        AtomItem(name="口苦", confidence=0.71),
    ]))

    hits, status = select_atoms("胃里堵得慌，嘴里发苦", NAMES, chat)

    assert status == "ok:2"
    assert [h.name for h in hits] == ["胃脘痞满", "口苦"]
    assert [h.confidence for h in hits] == pytest.approx([0.93, 0.71])
    # prompt 只给名称，不给定义
    _, _, user = chat.calls[0]
    assert "胃脘痞满" in user and "定义" not in user


def test_unknown_names_are_dropped_below_ratio() -> None:
    chat = FakeChat(AtomSelection(atoms=[
        AtomItem(name="胃脘痞满", confidence=0.9),
        AtomItem(name="口苦", confidence=0.8),
        AtomItem(name="嗳气", confidence=0.85),
        AtomItem(name="不存在的症状", confidence=0.99),  # 1/4 = 25%
    ]))

    hits, status = select_atoms("...", NAMES, chat)

    assert status == "ok:3"
    assert {h.name for h in hits} == {"胃脘痞满", "口苦", "嗳气"}
    assert "不存在的症状" not in {h.name for h in hits}


def test_unknown_ratio_over_30_percent_rejects_whole_result() -> None:
    chat = FakeChat(AtomSelection(atoms=[
        AtomItem(name="胃脘痞满", confidence=0.9),
        AtomItem(name="幻觉一", confidence=0.9),
        AtomItem(name="幻觉二", confidence=0.9),  # 2/3 > 30%
    ]))

    hits, status = select_atoms("...", NAMES, chat)

    assert hits == []
    assert status == "reject:unknown_ratio"


def test_llm_failure_returns_skip() -> None:
    chat = FakeChat(LLMUnavailable("no key"))

    hits, status = select_atoms("...", NAMES, chat)

    assert hits == []
    assert status == "skip:LLMUnavailable"


def test_normalize_replaces_text_symptoms_and_keeps_other_sources(fake_deps) -> None:
    deps = replace(
        fake_deps,
        llm=FakeChat(AtomSelection(atoms=[
            AtomItem(name="脘腹痞满", confidence=0.92),
        ])),
    )
    state = InferenceState.new("s").model_copy(update={
        "text": "脘腹痞满，口苦，舌淡苔白",
        "evidence": {
            "L1-S002": Evidence(atom_id="L1-S002", source="click", confidence=1.0),
            "L1-S003": Evidence(atom_id="L1-S003", source="doctor", confidence=1.0),
        },
    })

    out = normalize.run(state, deps)

    # LLM 只选了脘腹痞满：文本来源的口苦被替换掉，医生证据保留
    assert "L1-S007" in out.evidence
    assert out.evidence["L1-S007"].source == "text"
    assert out.evidence["L1-S003"].source == "doctor"
    assert out.evidence["L1-S002"].source == "click"
    # 文本里的舌象不归 LLM 管，必须保留
    assert "L1-T001" in out.evidence
    assert out.audit[-1].reason == "llm_atoms"
    assert out.audit[-1].detail == "ok:1"


def test_normalize_falls_back_to_rules_when_llm_fails(fake_deps) -> None:
    deps = replace(fake_deps, llm=FakeChat(LLMUnavailable("boom")))
    state = InferenceState.new("s").model_copy(update={"text": "脘腹痞满，口苦"})

    out = normalize.run(state, deps)

    assert {"L1-S007", "L1-S003"} <= set(out.evidence)
    assert out.audit[-1].reason == "llm_atoms"
    assert out.audit[-1].detail.startswith("skip:")
