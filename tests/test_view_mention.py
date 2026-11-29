from tcm_agent.state import initial_state
from tcm_agent.view import from_state


def test_pseudo_atom_never_appears_in_evidence(fake_deps) -> None:
    state = initial_state("s1")
    state["inference"] = state["inference"].with_other_mention("心里发慌")

    view = from_state(state, fake_deps)

    assert view.evidence == []
    assert [m.text for m in view.other_mentions] == ["心里发慌"]
    assert len(view.other_mentions[0].mention_id) == 8
