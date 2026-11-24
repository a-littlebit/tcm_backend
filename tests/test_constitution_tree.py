"""体质自检：跳题树、计分、分型、不可达分支。

题目 id 全是单字符，旧的 `pathIds.includes('J')` 与数组逐元素判断等价——
后端用数组只是更直白，不是修 bug。
"""

from __future__ import annotations

import pytest

from tcm_api.modules.constitution import tree


def test_first_question_is_organic() -> None:
    step = tree.advance({})
    assert step["step"] == "basic"
    assert step["question"]["key"] == "organic"


def test_organic_yes_short_circuits_to_referral() -> None:
    result = tree.advance({"organic": "yes"})
    assert result["done"] is True
    assert result["result"]["advice_key"] == "medical_referral"
    assert result["result"]["total_score"] == 0


def test_path_abdh() -> None:
    """路径 ABDH 只命中 BDH 一组伴随题，不是三组。"""
    answers = {"organic": "no", "A": "yes", "B": "yes", "D": "yes", "H": "yes"}
    result = tree.advance(answers)
    assert result["step"] == "accompany"
    assert result["question"]["key"] == "acc:mood"


def test_path_acf_reaches_moderate_spleen_cold() -> None:
    """核心 2 + 伴随 2 + 补充 2 = 6 → 中度、脾胃虚寒。"""
    answers = {
        "organic": "no",
        "A": "no", "C": "yes", "F": "yes",
        "acc:sweat": "yes", "acc:sleep": "yes",
        "sleep": "yes", "mood": "yes",
    }
    result = tree.advance(answers)
    assert result["done"] is True
    assert result["result"]["total_score"] == 6
    assert result["result"]["conclusion"] == "中度失调"
    assert result["result"]["subtype"] == "脾胃虚寒"
    assert result["result"]["advice_key"] == "moderate_spleen_cold"


def test_path_abek_is_food_stagnation_not_spleen_cold() -> None:
    """E 属于伴随的 JFE 组，但**不在分型条件里**，别被抢先判成脾胃虚寒。"""
    answers = {
        "organic": "no",
        "A": "yes", "B": "no", "E": "no", "K": "yes",
        "acc:sweat": "yes", "acc:mood": "yes",
        "sleep": "yes", "mood": "yes",
    }
    result = tree.advance(answers)
    assert result["done"] is True
    assert result["result"]["total_score"] == 6
    assert result["result"]["subtype"] == "食滞胃脘"
    assert result["result"]["advice_key"] == "moderate_food_stagnation"


def test_damp_heat_branch_is_unreachable() -> None:
    """A→C→G→N 最高 5 分，永远进不了中度——分支保留但实测不可达。"""
    answers = {
        "organic": "no",
        "A": "no", "C": "no", "G": "yes", "N": "yes",
        "acc:sleep": "yes",
        "sleep": "yes", "mood": "yes",
    }
    result = tree.advance(answers)
    assert result["result"]["total_score"] == 5
    assert result["result"]["advice_key"] == "mild"


def test_severe_branch_is_unreachable() -> None:
    """总分上限 6，>8 的 severe 是死代码，保留不删。"""
    assert max(tree.possible_totals()) == 6
    assert "severe" in tree.ADVICE_KEYS


def test_unknown_core_question_is_rejected() -> None:
    with pytest.raises(ValueError, match="X"):
        tree.advance({"organic": "no", "X": "yes"})


def test_unreachable_core_question_is_rejected() -> None:
    """A 答 yes 走 B 分支，C 就不该出现在答案里。"""
    with pytest.raises(ValueError, match="unreachable"):
        tree.advance({"organic": "no", "A": "yes", "C": "yes"})


def test_invalid_option_value_is_rejected() -> None:
    with pytest.raises(ValueError, match="option"):
        tree.advance({"organic": "maybe"})


def test_invalid_core_option_value_is_rejected() -> None:
    with pytest.raises(ValueError, match="option"):
        tree.advance({"organic": "no", "A": "maybe"})


def test_backtrack_drops_stale_accompany_answers() -> None:
    """回退改核心答案后，多余的 acc:* 被忽略而不是 422。"""
    answers = {
        "organic": "no", "A": "no", "C": "yes", "F": "yes",
        "acc:sweat": "yes", "acc:sleep": "yes", "acc:mood": "yes",
        "sleep": "yes", "mood": "yes",
    }
    # 前端回退是「从 answers 删掉最后作答的键」，F 与 C 都会先被删掉，
    # 不会残留终点题。这里如实模拟回退后的状态。
    changed = {**answers, "A": "yes"}
    changed = {k: v for k, v in changed.items() if k not in ("C", "F")}
    changed["B"] = "yes"
    changed["D"] = "yes"
    changed["H"] = "yes"
    changed = {k: v for k, v in changed.items() if k != "acc:sleep"}
    result = tree.advance(changed)
    assert result["done"] is True

def test_supplement_questions_have_concrete_referent() -> None:
    """补充题题干必须带具体症状，否则「是/否」没有所指。"""
    answers = {
        "organic": "no",
        "A": "no", "C": "yes", "F": "yes",     # 核心 2
        "acc:sweat": "yes", "acc:sleep": "yes",  # 伴随 2
    }
    step = tree.advance(answers)
    assert step["step"] == "supplement"
    assert "易醒" in step["question"]["title"]
    assert "失眠" in step["question"]["title"]
    assert step["question"]["options"] == [
        {"value": "yes", "label": "是"},
        {"value": "no", "label": "否"},
    ]
