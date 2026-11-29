from tcm_inference.domain.state import InferenceState, Stage
from tcm_inference.domain.evidence import Evidence


def test_evidence_change_resets_downstream():
    s = InferenceState.new("s1")
    s = s.with_evidence(Evidence(atom_id="L1-S001", source="text", confidence=1.0))
    s = s.model_copy(update={"stage": Stage.FORMULATED, "formulas": object()})
    s2 = s.with_evidence(Evidence(atom_id="L1-T002", source="doctor", confidence=1.0))
    assert s2.stage == Stage.NORMALIZED
    assert s2.formulas is None and s2.diagnosis is None
    assert s2.audit[-1].reason == "evidence_change"


def test_same_atom_overwrites_without_duplicating_evidence():
    s = InferenceState.new("s1")
    s = s.with_evidence(Evidence(atom_id="L1-T002", source="tongue_model", confidence=0.6))
    s = s.with_evidence(Evidence(atom_id="L1-T002", source="doctor", confidence=1.0,
                                 corrected_from="tongue_model"))
    assert len(s.evidence) == 1
    assert s.evidence["L1-T002"].source == "doctor"
    assert s.evidence["L1-T002"].confidence == 1.0
    assert [e.step for e in s.audit] == ["ingest", "ingest"]
    assert len(s.audit) == 2


def test_with_evidence_is_immutable():
    s0 = InferenceState.new("s1")
    s1 = s0.with_evidence(Evidence(atom_id="L1-S001", source="text", confidence=1.0))
    assert s0.evidence == {} and s0.audit == [] and s0.stage == Stage.CREATED
    assert len(s1.evidence) == 1 and len(s1.audit) == 1


from tcm_inference.retrieval.ancient import AncientHit


def test_evidence_change_clears_ancient_views() -> None:
    hit = AncientHit(name="半夏泻心汤", source="《伤寒论》")
    state = InferenceState.new("s").model_copy(update={
        "ancient_seen": {"半夏泻心汤": hit},
        "ancient_selected": (hit,),
    })

    after = state.with_evidence(
        Evidence(atom_id="L1-S001", source="agent", confidence=1.0)
    )

    assert after.ancient_seen == {}
    assert after.ancient_selected == ()


def test_other_mention_roundtrip() -> None:
    state = InferenceState.new("s").with_other_mention("心里发慌", turn=2)
    mention = state.other_mentions[0]

    assert mention.text == "心里发慌"
    assert mention.turn == 2
    assert len(mention.mention_id) == 8
    assert state.mention_texts() == ["心里发慌"]
    assert "L1-X-OTHER" not in state.evidence


def test_without_mention_removes_by_id() -> None:
    state = InferenceState.new("s").with_other_mention("心里发慌")
    mention_id = state.other_mentions[0].mention_id

    after = state.without_mention(mention_id)

    assert after.other_mentions == ()
    assert after.mention_texts() == []


def test_other_mention_keeps_stage_and_diagnosis() -> None:
    state = InferenceState.new("s").model_copy(update={"stage": Stage.NORMALIZED})
    after = state.with_other_mention("心里发慌")

    assert after.stage == Stage.NORMALIZED      # 不清阶段
    assert after.diagnosis is None


def test_profile_defaults_and_roundtrip() -> None:
    from tcm_inference.domain.profile import PatientProfile

    state = InferenceState.new("s")
    assert state.profile.age is None
    assert state.profile.conditions == []

    after = state.model_copy(update={
        "profile": PatientProfile(age=41, conditions=["高血压"]),
    })
    dumped = after.model_dump()
    assert dumped["profile"] == {
        "pregnant": False, "lactating": False, "menstruating": False,
        "age": 41, "sex": "unknown", "conditions": ["高血压"],
    }
