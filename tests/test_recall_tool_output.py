"""recall_atoms 给 Agent 的候选只要 name / definition。"""

from __future__ import annotations

import json

from tcm_agent.state import initial_state
from tcm_agent.tools.recall import RecallArgs, build
from tcm_inference.domain.state import Stage


def _state() -> dict:
    state = initial_state("s1")
    state["inference"] = state["inference"].model_copy(update={"stage": Stage.NORMALIZED})
    return state


def test_candidates_only_have_name_and_definition(fake_deps):
    out = build(fake_deps).handler(_state(), RecallArgs(query="胃脘隐痛"))
    payload = json.loads(out.message)
    candidates = payload["data"]["candidates"]
    assert candidates
    assert all(set(row) == {"name", "definition"} for row in candidates)
    top = candidates[0]
    assert top["name"] == "胃脘隐痛"
    assert top["definition"] == "胃脘隐痛的释义"


def test_hint_no_longer_mentions_atom_id(fake_deps):
    out = build(fake_deps).handler(_state(), RecallArgs(query="胃脘隐痛"))
    hint = json.loads(out.message)["data"]["hint"]
    assert "atom_id" not in hint
