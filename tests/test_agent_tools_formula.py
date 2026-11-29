"""recommend_formulas / search_ancient / recommend_ancient 的契约。"""

from __future__ import annotations

import json

import pytest

from tcm_agent.state import initial_state
from tcm_agent.tools import build_registry
from tcm_agent.tools.base import run_tool
from tcm_inference.domain.result import Candidate, DiagnosisSnapshot
from tcm_inference.domain.state import Stage


def _diagnosed(**extra):
    """已辨证且有 top：``sufficiency`` 对 confirmed 档直接放行，无需补证据。"""
    state = initial_state("s1")
    snap = DiagnosisSnapshot(
        top=Candidate(
            syndrome_id="S-01", name="寒热错杂证", tier="confirmed", score=1.0,
            m=1, s=0, t_ratio=0.0,
        ),
        candidates=[],
        round=1,
    )
    state["inference"] = state["inference"].model_copy(
        update={"stage": Stage.DIAGNOSED, "diagnosis": snap, **extra}
    )
    return state


def test_recommend_formulas_does_not_touch_ancient(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["recommend_formulas"], _diagnosed(),
        registry["recommend_formulas"].args_model(),
    )

    payload = json.loads(out.message)
    assert out.ok, payload
    assert "ancient" not in payload["data"]
    assert "search_ancient" in payload["data"]["note"]
    assert out.update["inference"].ancient is None
