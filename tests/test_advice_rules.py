"""调方规则：随症加减只列命中项；跨次四象限。"""

from __future__ import annotations

from tcm_api.modules.advice import rules

FORMULAS = [
    {
        "name": "半夏泻心汤",
        "composition": ["半夏", "黄连"],
        "dosage": "水煎服", "course": "7 剂",
        "safety_note": "注意禁忌",
        "modifications": [
            {"when": "嗳气", "when_atoms": ["L1-S010"], "add": ["代赭石"]},
            {"when": "便秘", "when_atoms": [], "add": ["大黄"]},
            {"when": "口苦", "when_atoms": ["L1-S003"], "add": ["柴胡"]},
        ],
    }
]


def test_only_matched_rules_are_returned() -> None:
    adjustments, skipped = rules.adjustments(FORMULAS, "半夏泻心汤", {"L1-S010"})
    assert [a["when"] for a in adjustments] == ["嗳气"]
    assert adjustments[0]["matched_atoms"] == ["L1-S010"]
    assert adjustments[0]["source"] == "atom"


def test_rules_without_atoms_go_to_skipped() -> None:
    adjustments, skipped = rules.adjustments(FORMULAS, "半夏泻心汤", {"L1-S010"})
    assert [s["when"] for s in skipped] == ["便秘"]
    assert skipped[0]["source"] == "no_atoms"


def test_no_keyword_matching() -> None:
    """口苦没命中就不返回；不拿 when 文本做关键词猜测。"""
    adjustments, skipped = rules.adjustments(FORMULAS, "半夏泻心汤", {"L1-S010"})
    assert "口苦" not in [a["when"] for a in adjustments]
    assert "口苦" not in [s["when"] for s in skipped]


def test_unknown_formula_returns_empty() -> None:
    assert rules.adjustments(FORMULAS, "不存在", {"L1-S010"}) == ([], [])


def test_verdict_quadrants() -> None:
    assert rules.verdict(6, False)["kind"] == "continue"
    assert rules.verdict(6, True)["kind"] == "adjust"
    assert rules.verdict(-1, False)["kind"] == "adjust"
    assert rules.verdict(-1, True)["kind"] == "reassess"


def test_verdict_without_scale_uses_syndrome_only() -> None:
    result = rules.verdict(None, True)
    assert result["kind"] == "reassess"
    assert result["basis"]["scale_delta"] is None
    assert rules.verdict(None, False)["kind"] == "continue"
