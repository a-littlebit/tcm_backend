from tcm_agent.state import initial_state
from tcm_agent.view import from_state
from tcm_inference.retrieval.ancient import AncientHit


def test_ancient_view_uses_selected_only(fake_deps) -> None:
    state = initial_state("s1")
    hit = AncientHit(
        name="半夏泻心汤", source="《伤寒论》", function="和胃降逆",
        composition=("半夏 10g",), usage="水煎服",
    )
    state["inference"] = state["inference"].model_copy(update={
        "ancient_selected": (hit,),
    })

    view = from_state(state, fake_deps)

    assert [row.name for row in view.ancient] == ["半夏泻心汤"]
    assert view.ancient[0].composition_raw == "半夏 10g"
    assert view.ancient[0].usage == "水煎服"
    assert "direction" not in view.ancient[0].model_dump()


def test_empty_selection_renders_empty_ancient(fake_deps) -> None:
    view = from_state(initial_state("s1"), fake_deps)
    assert view.ancient == []
