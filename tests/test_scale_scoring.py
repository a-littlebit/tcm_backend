"""44 题计分。口径照抄旧 EffectivenessAssessment.vue 的 calculateScore。"""

from __future__ import annotations

import pytest

from tcm_api.modules.scale import definition, scoring


def _answers(value: int) -> dict[str, int]:
    return {str(i): value for i in range(1, 45)}


def test_all_zero_scores_full_marks() -> None:
    scores = scoring.score(_answers(0))
    assert scores["total"] == 100
    assert all(round(v) == 100 for v in scores["domains"].values())


def test_all_three_scores_zero() -> None:
    scores = scoring.score(_answers(3))
    assert scores["total"] == 0
    assert all(round(v) == 0 for v in scores["domains"].values())


def test_half_way_is_sixty_seven() -> None:
    scores = scoring.score(_answers(1))
    assert round(scores["domains"]["physiological"]) == 67
    assert scores["total"] == 67


def test_total_uses_documented_weights() -> None:
    answers = {str(i): 0 for i in range(1, 45)}
    for i in range(1, 31):
        answers[str(i)] = 3
    scores = scoring.score(answers)
    assert scores["total"] == 75


def test_factors_follow_question_ranges() -> None:
    scores = scoring.score(_answers(2))
    assert set(scores["factors"]) == {f"F{i}" for i in range(1, 10)}
    assert round(scores["factors"]["F1"]) == 33


def test_unanswered_question_does_not_dilute_domain() -> None:
    scores = scoring.score({"1": 0})
    assert round(scores["domains"]["physiological"]) == 100


def test_validate_reports_missing_ids() -> None:
    assert scoring.validate({str(i): 1 for i in range(1, 40)}) == [40, 41, 42, 43, 44]


def test_validate_rejects_out_of_range_value() -> None:
    answers = _answers(1)
    answers["7"] = 5
    with pytest.raises(ValueError, match="7"):
        scoring.validate(answers)


def test_validate_rejects_unknown_question() -> None:
    answers = _answers(1)
    answers["45"] = 1
    with pytest.raises(ValueError, match="45"):
        scoring.validate(answers)


def test_definition_covers_44_questions() -> None:
    assert len(definition.QUESTIONS) == 44
    assert [q["id"] for q in definition.QUESTIONS] == list(range(1, 45))
    assert definition.DOMAINS[0]["key"] == "physiological"
    assert sum(len(d["factors"]) for d in definition.DOMAINS) == 9
