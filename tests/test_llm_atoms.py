"""结构化原子识别（全部 FakeChat，不联网）。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import InferenceState
from tcm_inference.llm.atoms import AtomItem, AtomSelection, select_atoms
from tcm_inference.llm.chat import LLMUnavailable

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
