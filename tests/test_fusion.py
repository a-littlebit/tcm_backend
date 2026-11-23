"""古籍融合判定（全部 FakeChat，不联网）。"""

from __future__ import annotations

from dataclasses import replace

from tcm_inference.domain.state import InferenceState
from tcm_inference.llm.chat import LLMUnavailable
from tcm_inference.llm.fusion import (
    FusionItem,
    FusionJudgement,
    judge,
    judge_formulas,
    judge_query,
)
from tcm_inference.retrieval.ancient import AncientEvidence, AncientHit
from tcm_inference.steps import ancient
from tcm_inference.steps.base import FormulaItem, Result


class FakeChat:
    def __init__(self, result: FusionJudgement | Exception) -> None:
        self.result = result
        self.calls: list[tuple[object, str, str]] = []

    def invoke(self, schema, system: str, user: str):
        self.calls.append((schema, system, user))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _hit(name: str, function: str = "温中散寒") -> AncientHit:
    return AncientHit(name=name, function=function, score=0.8, origin="index")


def test_judge_caps_candidates_at_fifteen() -> None:
    candidates = [_hit(f"方-{i:02d}") for i in range(20)]
    chat = FakeChat(FusionJudgement(verdicts=[
        FusionItem(name=f"方-{i:02d}", relevance="match", basis="温中散寒")
        for i in range(20)
    ]))

    out = judge("胃里堵得慌", "寒热错杂", candidates, chat)

    assert len(out) == 15
    assert [hit.name for hit, _ in out] == [f"方-{i:02d}" for i in range(15)]
    _, _, user = chat.calls[0]
    assert "[15]" in user
    assert "[16]" not in user


def test_invalid_and_opposite_are_kept_and_marked() -> None:
    candidates = [_hit("方-甲"), _hit("方-乙")]
    chat = FakeChat(FusionJudgement(verdicts=[
        FusionItem(
            name="方-甲", relevance="invalid", basis="寒热相反", direction="opposite"
        ),
        FusionItem(
            name="方-乙", relevance="weak", basis="证据不足", direction="unknown"
        ),
    ]))

    out = judge("胃里堵得慌", "寒热错杂", candidates, chat)

    assert len(out) == 2
    by_name = {hit.name: verdict for hit, verdict in out}
    assert by_name["方-甲"].relevance == "invalid"
    assert by_name["方-甲"].direction == "opposite"
    assert by_name["方-乙"].relevance == "weak"


def test_llm_failure_returns_empty_skip_and_keeps_candidates() -> None:
    candidates = [_hit("方-甲"), _hit("方-乙")]
    chat = FakeChat(LLMUnavailable("boom"))

    out = judge("胃里堵得慌", "寒热错杂", candidates, chat)

    assert out == []
    assert out.status == "skip"
    assert [hit.name for hit in candidates] == ["方-甲", "方-乙"]


def _state_with_formula() -> InferenceState:
    return InferenceState.new("s").model_copy(update={
        "text": "胃里堵得慌，吃一点就胀",
        "formulas": Result(
            tier="confirmed",
            syndrome_id="S-01",
            syndrome="寒热错杂",
            primary=(FormulaItem(name="半夏泻心汤"),),
        ),
    })


class FakeAncient:
    def __init__(self, evidence: AncientEvidence) -> None:
        self.evidence = evidence
        self.calls: list[dict] = []

    def retrieve(self, **kwargs):
        self.calls.append(kwargs)
        return self.evidence


def test_ancient_step_keeps_mapped_when_fusion_fails(fake_deps) -> None:
    evidence = AncientEvidence(
        mapped=(_hit("方-甲"),),
        merged=(_hit("方-甲"),),
        status="ok",
    )
    deps = replace(
        fake_deps, ancient=FakeAncient(evidence), llm=FakeChat(LLMUnavailable("boom"))
    )

    out = ancient.run(_state_with_formula(), deps)

    assert out.ancient is not None
    assert out.ancient.mapped == evidence.mapped
    assert out.ancient.merged == evidence.merged
    assert out.ancient.verdicts == ()
    assert out.audit[-1].reason == "fusion_skipped"


def test_ancient_step_writes_verdicts(fake_deps) -> None:
    evidence = AncientEvidence(
        mapped=(_hit("方-甲"), _hit("方-乙")),
        merged=(_hit("方-甲"), _hit("方-乙")),
        status="ok",
    )
    deps = replace(
        fake_deps,
        ancient=FakeAncient(evidence),
        llm=FakeChat(FusionJudgement(verdicts=[
            FusionItem(name="方-甲", relevance="match", basis="温中散寒"),
            FusionItem(name="方-乙", relevance="invalid", basis="方向相反",
                       direction="opposite"),
        ])),
    )

    out = ancient.run(_state_with_formula(), deps)

    assert out.ancient is not None
    assert [name for name, _ in out.ancient.verdicts] == ["方-甲", "方-乙"]
    assert out.ancient.verdicts[1][1].relevance == "invalid"
    assert out.audit[-1].reason == "fusion"
    assert out.audit[-1].detail == "ok:2"


# ---- 仲裁输入改用原子原话 ----


def test_judge_query_dedupes_and_joins_quotes() -> None:
    assert judge_query(["胃里堵得慌", " 胃里堵得慌 ", "", "吃一点就胀"]) == (
        "胃里堵得慌；吃一点就胀"
    )


def test_judge_formulas_prompt_uses_quotes_not_text() -> None:
    candidates = [_hit("方-甲")]
    chat = FakeChat(FusionJudgement(verdicts=[
        FusionItem(name="方-甲", relevance="match", basis="温中散寒"),
    ]))

    out = judge_formulas(["胃里堵得慌", "大便发黑"], "寒热错杂", candidates, chat)

    _, _, user = chat.calls[0]
    assert "胃里堵得慌；大便发黑" in user
    assert len(out) == 1


def test_ancient_step_passes_quotes_to_arbitration(fake_deps) -> None:
    evidence = AncientEvidence(mapped=(_hit("方-甲"),), merged=(_hit("方-甲"),), status="ok")
    chat = FakeChat(FusionJudgement(verdicts=[
        FusionItem(name="方-甲", relevance="match", basis="温中散寒"),
    ]))
    deps = replace(fake_deps, ancient=FakeAncient(evidence), llm=chat)

    ancient.run(_state_with_formula(), deps, query_text="胃胀", quotes=["饭后胀得厉害"])

    assert "饭后胀得厉害" in chat.calls[0][2]
    assert "胃里堵得慌，吃一点就胀" not in chat.calls[0][2]


def test_ancient_step_query_text_overrides_semantic_query(fake_deps) -> None:
    evidence = AncientEvidence(mapped=(_hit("方-甲"),), merged=(_hit("方-甲"),), status="ok")
    fake = FakeAncient(evidence)
    deps = replace(fake_deps, ancient=fake)

    ancient.run(_state_with_formula(), deps, query_text="痞满 胀满")

    assert fake.calls[0]["query_text"] == "痞满 胀满"
