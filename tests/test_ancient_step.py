"""steps.ancient：检索、累积与门控。"""

from __future__ import annotations

import pytest

from tcm_inference.domain.result import DiagnosisSnapshot, Candidate
from tcm_inference.domain.state import InferenceState, Stage
from tcm_inference.retrieval.ancient import AncientEvidence, AncientHit
from tcm_inference.steps import ancient
from tcm_inference.steps.base import Deps, StepNotReady


class FakeAncient:
    def __init__(self, names: list[str]) -> None:
        self.names = names
        self.calls: list[dict] = []

    def retrieve(self, **kwargs) -> AncientEvidence:
        self.calls.append(kwargs)
        hits = tuple(AncientHit(name=n, source="《伤寒论》", function="和胃") for n in self.names)
        return AncientEvidence(semantic=hits, merged=hits, status="ok")


def _diagnosed() -> InferenceState:
    state = InferenceState.new("s")
    snap = DiagnosisSnapshot(
        top=Candidate(
            syndrome_id="S-01", name="寒热错杂证", tier="confirmed", score=1.0,
            m=1, s=0, t_ratio=0.0,
        ),
        candidates=[],
        round=1,
    )
    return state.model_copy(update={"stage": Stage.DIAGNOSED, "diagnosis": snap})


def test_precheck_requires_diagnosis() -> None:
    with pytest.raises(StepNotReady) as exc:
        ancient.run(InferenceState.new("s"), Deps(repo=object(), ancient=FakeAncient(["方-甲"])))
    assert exc.value.code == "no_diagnosis"


def test_retrieve_accumulates_seen_without_overwriting() -> None:
    deps = Deps(repo=object(), ancient=FakeAncient(["方-甲", "方-乙"]))
    state = _diagnosed()

    once = ancient.run(state, deps, query_text="痞满")
    twice = ancient.run(once, deps, query_text="胀满")

    assert list(twice.ancient_seen) == ["方-甲", "方-乙"]   # 名称去重
    assert twice.ancient_selected == ()                      # 检索不改选择
    assert twice.audit[-1].reason == "retrieved"


def test_no_ancient_dependency_is_skipped_not_failed() -> None:
    deps = Deps(repo=object(), ancient=None)
    out = ancient.run(_diagnosed(), deps, query_text="痞满")

    assert out.ancient is None
    assert out.audit[-1].reason == "skipped"
