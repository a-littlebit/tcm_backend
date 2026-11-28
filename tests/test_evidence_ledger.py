"""证据账本：删除留痕、库外伪原子、证据变更的失效口径。

Agent 层要能「删自己加的症状」而不丢留痕、也要能让库外症状参与红旗却不
参与判据。这两件事都由状态层保证，所以在这里直接锁死语义。
"""

from __future__ import annotations

from tcm_inference.domain.evidence import PSEUDO_ATOM_ID, Evidence
from tcm_inference.domain.state import InferenceState, Stage
from tcm_inference.steps import diagnose, formulas, ingest
from tcm_inference.steps.base import StepNotReady, symptom_hits

FULL_TEXT = "胃脘隐痛喜温喜按，口苦，食欲不振，大便溏薄，舌淡苔白，脉沉弱"
FULL_ATOMS = ("L1-S001", "L1-S002", "L1-S003", "L1-S004", "L1-S005",
              "L1-T001", "L1-T002", "L1-T003")


def _diagnosed(deps) -> InferenceState:
    s = ingest.text(InferenceState.new("s"), FULL_TEXT, deps)
    for atom_id in FULL_ATOMS:
        s = s.with_evidence(
            Evidence(atom_id=atom_id, source="text", confidence=1.0)
        )
    return diagnose.run(s, deps)


def _removed(state: InferenceState, atom_id: str) -> InferenceState:
    ev = dict(state.evidence)
    ev[atom_id] = ev[atom_id].model_copy(update={"status": "removed_by_agent"})
    return state.model_copy(update={"evidence": ev})


# ---- 删除留痕 ----


def test_removed_evidence_keeps_value_but_leaves_hits(fake_deps) -> None:
    state = _diagnosed(fake_deps)
    assert "L1-S004" in {h.atom_id for h in symptom_hits(state, fake_deps.repo)}

    out = _removed(state, "L1-S004")

    assert out.evidence["L1-S004"].status == "removed_by_agent"
    assert out.evidence["L1-S004"].confidence == 1.0  # 原值保留，面板还能灰显
    assert "L1-S004" not in {h.atom_id for h in symptom_hits(out, fake_deps.repo)}
    assert "L1-S004" not in out.active_ids()


def test_removed_evidence_lowers_confirmed_count(fake_deps) -> None:
    state = _diagnosed(fake_deps)
    ok, before = formulas.sufficiency(state, fake_deps)
    assert ok is True

    out = _removed(state, "L1-S004")

    _, after = formulas.sufficiency(out, fake_deps)
    assert after == before - 1


def test_removed_evidence_is_not_revived_by_same_atom_write(fake_deps) -> None:
    """撤回后再写同一条，只有显式写入能复活它；追加文本不会。

    文本→原子的映射已交给 Agent，程序侧不再有「重新匹配把删掉的症状捞回来」
    这条路，所以这里只锁状态层语义：撤回是留痕，不是删除。
    """
    state = _diagnosed(fake_deps)
    out = _removed(state, "L1-S004")

    again = ingest.text(out, "食欲不振", fake_deps)

    assert again.evidence["L1-S004"].status == "removed_by_agent"
    assert "L1-S004" not in again.active_ids()


# ---- 库外伪原子 ----


def test_pseudo_atom_is_skipped_by_hits_and_scoring(fake_deps) -> None:
    state = InferenceState.new("s").with_evidence(
        Evidence(atom_id="L1-S001", source="agent", confidence=1.0)
    )
    state = state.with_mention("心里发慌")

    hits = symptom_hits(state, fake_deps.repo)

    assert [h.atom_id for h in hits] == ["L1-S001"]
    assert PSEUDO_ATOM_ID in state.active_ids()  # 仍在账上，只是不参与打分


def test_pseudo_atom_alone_cannot_diagnose(fake_deps) -> None:
    state = InferenceState.new("s").with_mention("心里发慌")

    try:
        diagnose.run(state, fake_deps)
    except StepNotReady as exc:
        assert exc.code == "no_evidence"
    else:  # pragma: no cover - 保护性断言
        raise AssertionError("库外症状不应支撑辨证")


def test_mentions_accumulate_into_one_entry(fake_deps) -> None:
    state = InferenceState.new("s").with_mention("心里发慌")
    state = state.with_mention("睡着出汗")

    entry = state.evidence[PSEUDO_ATOM_ID]
    assert [m.text for m in entry.mentions] == ["心里发慌", "睡着出汗"]
    assert state.mention_texts() == ["心里发慌", "睡着出汗"]


# ---- 证据变更的失效口径 ----


def test_evidence_change_clears_downstream_and_red_flags(fake_deps) -> None:
    state = _diagnosed(fake_deps)
    state = state.model_copy(update={
        "red_flags": [],
        "formulas": object(),
        "followup": object(),
        "ancient": object(),
    })

    out = state.with_evidence(
        Evidence(atom_id="L1-S006", source="agent", confidence=1.0)
    )

    assert out.stage == Stage.NORMALIZED
    assert out.diagnosis is None and out.followup is None
    assert out.formulas is None and out.ancient is None


def test_red_flag_text_covers_text_raw_and_mentions(fake_deps) -> None:
    state = InferenceState.new("s").model_copy(update={"text": "胃脘隐痛"})
    state = state.with_evidence(
        Evidence(atom_id="L1-S001", source="agent", confidence=1.0, raw="胃里隐隐作痛")
    )
    state = state.with_mention("大便发黑")

    blob = state.red_flag_text()

    assert "胃脘隐痛" in blob and "胃里隐隐作痛" in blob and "大便发黑" in blob


def test_removed_evidence_leaves_red_flag_scan(fake_deps) -> None:
    state = InferenceState.new("s").with_evidence(
        Evidence(atom_id="L1-S001", source="agent", confidence=1.0, raw="胃里发烫")
    )
    out = _removed(state, "L1-S001")

    assert "胃里发烫" not in out.red_flag_text()


# ---- 充分性闸门 ----


def test_sufficiency_without_diagnosis(fake_deps) -> None:
    state = InferenceState.new("s").with_evidence(
        Evidence(atom_id="L1-S001", source="agent", confidence=1.0)
    )

    assert formulas.sufficiency(state, fake_deps) == (False, 0)
