"""add_symptoms 成功信封：有建议才带 suggested_atoms。"""

from __future__ import annotations

import json

import pytest

from tcm_agent.tools import evidence as evidence_mod
from tcm_agent.tools.evidence import AddSymptomsArgs, build_add
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import InferenceState, Stage


def _state(evidence=()):
    state = InferenceState(session_id="t")
    for e in evidence:
        state = state.with_evidence(e)
    return {"inference": state, "turn": 1, "version": 0}


def _data(out):
    return json.loads(out.message)["data"]


def test_suggested_atoms_present(fake_deps):
    """有实际新增且未命中红旗时，带字符串数组字段。"""
    out = build_add(fake_deps).handler(
        _state(),
        AddSymptomsArgs(items=[{"name": "胃脘隐痛", "raw": "胃痛"}]),
    )
    data = _data(out)
    assert isinstance(data["suggested_atoms"], list)
    assert all(isinstance(x, str) for x in data["suggested_atoms"])
    assert data["suggested_atoms"] == ["脘腹痞满", "食欲不振"]


def test_no_suggestion_when_all_skipped(fake_deps):
    """医生已点选的证据被跳过 → added 为空 → 字段不出现。"""
    existing = Evidence(atom_id="L1-S001", source="doctor", confidence=1.0)
    out = build_add(fake_deps).handler(
        _state([existing]),
        AddSymptomsArgs(items=[{"name": "胃脘隐痛"}]),
    )
    data = _data(out)
    assert data["added"] == []
    assert data["skipped"] == ["L1-S001"]
    assert "suggested_atoms" not in data


def test_no_suggestion_when_halted(fake_deps, monkeypatch):
    """红旗命中 halted=True → 不调用纯函数 → 字段不出现。"""

    def halted(state, deps, profile):
        return state.model_copy(update={"stage": Stage.HALTED})

    def forbidden(*args, **kwargs):
        raise AssertionError("halted 时不应调用 suggest_next_atoms")

    monkeypatch.setattr(evidence_mod.redflag_step, "run", halted)
    monkeypatch.setattr(evidence_mod, "suggest_next_atoms", forbidden, raising=False)

    out = build_add(fake_deps).handler(
        _state(),
        AddSymptomsArgs(items=[{"name": "胃脘隐痛", "raw": "胃痛"}]),
    )
    data = _data(out)
    assert data["halted"] is True
    assert "suggested_atoms" not in data


def test_accepts_name_only_without_atom_id(fake_deps):
    """工具契约只看 name：atom_id 不再出现在参数里。"""
    out = build_add(fake_deps).handler(
        _state(),
        AddSymptomsArgs(items=[{"name": "胃脘隐痛"}]),
    )
    assert _data(out)["added"] == ["L1-S001"]


def test_reminders_for_missing_tongue_and_pulse(fake_deps):
    out = build_add(fake_deps).handler(
        _state(),
        AddSymptomsArgs(items=[{"name": "胃脘隐痛"}]),
    )
    assert _data(out)["reminders"] == [
        "请提醒用户录入舌象", "请提醒用户录入脉象"
    ]


def test_no_reminders_when_both_modalities_present(fake_deps):
    from tcm_inference.domain.evidence import Evidence

    state = _state([
        Evidence(atom_id="L1-T001", source="doctor", confidence=1.0),
        Evidence(atom_id="L1-P001", source="doctor", confidence=1.0),
    ])
    out = build_add(fake_deps).handler(
        state,
        AddSymptomsArgs(items=[{"name": "胃脘隐痛"}]),
    )
    assert "reminders" not in _data(out)


def test_atom_id_alone_is_rejected(fake_deps):
    """参数契约只认 name；atom_id 字段已被移除，单独传会被忽略并报 missing_name。"""
    from tcm_agent.tools.base import ToolError

    with pytest.raises(ToolError) as exc:
        build_add(fake_deps).handler(
            _state(), AddSymptomsArgs(items=[{"atom_id": "L1-S001"}])
        )
    assert exc.value.code == "missing_name"


def test_atom_id_alone_is_rejected(fake_deps):
    """参数契约只认 name；atom_id 字段已被移除，单独传会被忽略并报 missing_name。"""
    from tcm_agent.tools.base import ToolError

    with pytest.raises(ToolError) as exc:
        build_add(fake_deps).handler(
            _state(), AddSymptomsArgs(items=[{"atom_id": "L1-S001"}])
        )
    assert exc.value.code == "missing_name"
