"""add_symptoms / remove_symptom 只认 id 与精确原子名。"""

from __future__ import annotations

import json

import pytest

from tcm_agent.state import initial_state
from tcm_agent.tools import build_registry
from tcm_agent.tools.base import run_tool
from tcm_inference.domain.state import Stage


def _editable() -> dict:
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(update={"stage": Stage.NORMALIZED})
    return state


def test_exact_name_is_recorded_with_raw(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["add_symptoms"], _editable(),
        registry["add_symptoms"].args_model(
            items=[{"name": "胃脘隐痛", "raw": "胃里隐隐地疼"}]
        ),
    )
    payload = json.loads(out.message)
    assert out.ok, payload
    evidence = out.update["inference"].evidence["L1-S001"]
    assert evidence.raw == "胃里隐隐地疼"


def test_wrong_name_is_unknown_atom(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["add_symptoms"], _editable(),
        registry["add_symptoms"].args_model(items=[{"name": "胃里不得劲"}]),
    )
    payload = json.loads(out.message)
    assert out.ok is False
    assert payload["error"] == "unknown_atom"
    assert "recall_atoms" in payload["reason"]


def test_raw_only_is_missing_name(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["add_symptoms"], _editable(),
        registry["add_symptoms"].args_model(items=[{"raw": "心里发慌"}]),
    )
    payload = json.loads(out.message)
    assert out.ok is False
    assert payload["error"] == "missing_name"
    assert "record_other_mention" in payload["reason"]


def test_remove_wrong_name_is_unknown_atom(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["remove_symptom"], _editable(),
        registry["remove_symptom"].args_model(atom_id="胃里不得劲"),
    )
    assert json.loads(out.message)["error"] == "unknown_atom"


def test_denied_atom_is_not_re_added(fake_deps) -> None:
    """患者否认过的原子，Agent 不能靠重新录入翻回 active。"""
    from tcm_inference.domain.evidence import Evidence

    state = _editable()
    state["inference"] = state["inference"].with_evidence(Evidence(
        atom_id="L1-S001", source="agent", status="denied_by_agent",
        confidence=1.0, reason="患者否认"))

    registry = build_registry(fake_deps)
    out = run_tool(
        registry["add_symptoms"], state,
        registry["add_symptoms"].args_model(items=[{"name": "胃脘隐痛"}]),
    )

    payload = json.loads(out.message)
    assert out.ok, payload
    assert payload["data"]["denied"] == ["L1-S001"]
    assert payload["data"]["added"] == []
    assert out.update["inference"].evidence["L1-S001"].status == "denied_by_agent"
