"""record_other_mention / forget_other_mention 的契约。"""

from __future__ import annotations

import json

from tcm_agent.state import initial_state
from tcm_agent.tools import build_registry
from tcm_agent.tools.base import run_tool
from tcm_inference.domain.state import Stage


def test_record_returns_id_and_keeps_stage(fake_deps) -> None:
    registry = build_registry(fake_deps)
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(update={"stage": Stage.NORMALIZED})

    out = run_tool(
        registry["record_other_mention"], state,
        registry["record_other_mention"].args_model(text="心里发慌"),
    )

    payload = json.loads(out.message)
    assert out.ok, payload
    mention_id = payload["data"]["mention_id"]
    assert len(mention_id) == 8
    after = out.update["inference"]
    assert after.stage == Stage.NORMALIZED
    assert after.mention_texts() == ["心里发慌"]


def test_forget_unknown_id_is_rejected(fake_deps) -> None:
    registry = build_registry(fake_deps)
    out = run_tool(
        registry["forget_other_mention"], initial_state("s1"),
        registry["forget_other_mention"].args_model(mention_id="nope"),
    )
    assert json.loads(out.message)["error"] == "unknown_mention"


def test_forget_removes_recorded_mention(fake_deps) -> None:
    registry = build_registry(fake_deps)
    recorded = run_tool(
        registry["record_other_mention"], initial_state("s1"),
        registry["record_other_mention"].args_model(text="心里发慌"),
    )
    mention_id = json.loads(recorded.message)["data"]["mention_id"]

    out = run_tool(
        registry["forget_other_mention"], recorded.update,
        registry["forget_other_mention"].args_model(mention_id=mention_id),
    )

    assert out.ok
    assert out.update["inference"].other_mentions == ()
