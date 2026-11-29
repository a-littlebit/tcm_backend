from tcm_agent.state import tools_for
from tcm_inference.domain.state import Stage


def test_diagnosed_exposes_both_ancient_tools() -> None:
    tools = tools_for(Stage.DIAGNOSED)
    assert "search_ancient" in tools
    assert "recommend_ancient" in tools
    assert "recommend_formulas" in tools


def test_formulated_can_still_search_and_select() -> None:
    tools = tools_for(Stage.FORMULATED)
    assert "search_ancient" in tools
    assert "recommend_ancient" in tools


def test_evidence_tools_carry_mention_tools() -> None:
    for stage in (Stage.CREATED, Stage.NORMALIZED, Stage.AWAITING_FOLLOWUP):
        tools = tools_for(stage)
        assert "record_other_mention" in tools
        assert "forget_other_mention" in tools
