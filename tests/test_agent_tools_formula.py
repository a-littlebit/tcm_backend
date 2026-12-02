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
    """已辨证且唯一 confirmed：出方闸门放行，无需补证据。"""
    state = initial_state("s1")
    cand = Candidate(
        syndrome_id="S-01", name="寒热错杂证", tier="confirmed",
        m=2, s=2, t_ratio=0.0, need=0,
        min_primary=2, min_secondary=2,
    )
    snap = DiagnosisSnapshot(top=cand, candidates=[cand])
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


class _FakeAncient:
    def __init__(self, names):
        self.names = names

    def retrieve(self, **kwargs):
        from tcm_inference.retrieval.ancient import AncientEvidence, AncientHit
        hits = tuple(
            AncientHit(name=n, source="《伤寒论》", function="和胃", usage="水煎服",
                       composition=("半夏 10g",))
            for n in self.names
        )
        return AncientEvidence(semantic=hits, merged=hits, status="ok")


@pytest.fixture
def ancient_deps(fake_repo):
    from tcm_inference.steps.base import Deps
    return Deps(repo=fake_repo, ancient=_FakeAncient(["方-甲", "方-乙", "方-丙"]))


def test_search_ancient_works_before_formulas(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    out = run_tool(registry["search_ancient"], _diagnosed(), registry["search_ancient"].args_model(keywords="痞满"))

    payload = json.loads(out.message)
    assert out.ok, payload
    names = [row["name"] for row in payload["data"]["candidates"]]
    assert names == ["方-甲", "方-乙", "方-丙"]
    assert set(payload["data"]["candidates"][0]) == {
        "name", "source", "function", "composition_raw", "usage"
    }


def test_search_ancient_respects_top_k(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    out = run_tool(
        registry["search_ancient"], _diagnosed(),
        registry["search_ancient"].args_model(keywords="痞满", top_k=2),
    )
    payload = json.loads(out.message)
    assert [row["name"] for row in payload["data"]["candidates"]] == ["方-甲", "方-乙"]


def _with_seen(names=("方-甲", "方-乙")):
    from tcm_inference.retrieval.ancient import AncientHit
    seen = {n: AncientHit(name=n, source="《伤寒论》") for n in names}
    return _diagnosed(ancient_seen=seen)


def test_recommend_ancient_rejects_unseen_name(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    out = run_tool(
        registry["recommend_ancient"], _with_seen(),
        registry["recommend_ancient"].args_model(names=["没查过的方"]),
    )
    payload = json.loads(out.message)
    assert out.ok is False
    assert payload["error"] == "unknown_candidate"


def test_recommend_ancient_rejects_more_than_five(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    names = [f"方-{i}" for i in range(6)]
    out = run_tool(
        registry["recommend_ancient"], _with_seen(tuple(names)),
        registry["recommend_ancient"].args_model(names=names),
    )
    assert json.loads(out.message)["error"] == "too_many_selected"


def test_recommend_ancient_is_idempotent_and_survives_new_search(ancient_deps) -> None:
    registry = build_registry(ancient_deps)
    first = run_tool(
        registry["recommend_ancient"], _with_seen(),
        registry["recommend_ancient"].args_model(names=["方-甲"]),
    )
    second = run_tool(
        registry["recommend_ancient"], first.update,
        registry["recommend_ancient"].args_model(names=["方-乙"]),
    )
    picked = second.update["inference"].ancient_selected
    assert [hit.name for hit in picked] == ["方-乙"]      # 覆盖而非累加

    searched = run_tool(
        registry["search_ancient"], second.update,
        registry["search_ancient"].args_model(keywords="痞满"),
    )
    assert [h.name for h in searched.update["inference"].ancient_selected] == ["方-乙"]


def test_recommend_formulas_rejects_composite(fake_deps) -> None:
    """多证同时成立：不出方，返回 composite_suspected 让医生介入。"""
    state = _diagnosed()
    a = Candidate(
        syndrome_id="S-01", name="寒热错杂证", tier="confirmed",
        m=2, s=2, need=0,
    )
    b = Candidate(
        syndrome_id="S-04", name="脾胃湿热证", tier="confirmed",
        m=2, s=2, need=0,
    )
    state["inference"] = state["inference"].model_copy(
        update={"diagnosis": DiagnosisSnapshot(top=a, candidates=[a, b])}
    )

    registry = build_registry(fake_deps)
    out = run_tool(
        registry["recommend_formulas"], state,
        registry["recommend_formulas"].args_model(),
    )

    payload = json.loads(out.message)
    assert not out.ok
    assert payload["error"] == "composite_suspected"
