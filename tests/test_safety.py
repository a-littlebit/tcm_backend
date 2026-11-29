"""方剂安全校验（safety）的机制锁定。

规则数据全部由最小 FakeRepo 内联提供，不读知识文件、不依赖发布包。
覆盖：十八反拦截、妊娠慎用降级、红旗命中且中断、正常方放行。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tcm_inference.safety import PatientProfile, check_formula, check_red_flags


@dataclass
class Formula:
    name: str = "测试方"
    composition: list[str] = field(default_factory=list)


class FakeRepo:
    """只实现 safety 需要的仓储方法。"""

    def __init__(self, *, herbs: dict, safety: dict, red_flags: list[dict] | None = None):
        self._herbs = herbs
        self._safety = safety
        self._red_flags = red_flags or []
        self._records: dict[str, dict] = {}
        for h in herbs.get("herbs") or []:
            self._records.setdefault(h["name"], h)
            for alias in h.get("aliases") or []:
                self._records.setdefault(alias, h)
        for alias, canon in (herbs.get("name_resolution") or {}).items():
            rec = self._records.get(canon)
            if rec is not None:
                self._records.setdefault(alias, rec)

    def meta(self, key):
        if key == "safety":
            return self._safety
        if key == "syndromes":
            return {"syndromes": [], "groups": {}, "red_flags": self._red_flags}
        raise KeyError(key)

    def syndromes(self):
        return []

    def herbs(self):
        return self._herbs

    def resolve_herb(self, name):
        rec = self._records.get(name)
        return rec["name"] if rec else None


HERBS = {
    "herbs": [
        {"name": "甘草", "aliases": ["炙甘草"], "is_toxic": False, "toxicity_level": 0},
        {
            "name": "甘遂",
            "aliases": [],
            "is_toxic": True,
            "toxicity_level": 2,
            "toxicity_labels": ["有毒"],
        },
        {
            "name": "附子",
            "aliases": [],
            "is_toxic": True,
            "toxicity_level": 2,
            "toxicity_labels": ["有毒"],
        },
        {"name": "白术", "aliases": [], "is_toxic": False, "toxicity_level": 0},
    ],
    "name_resolution": {"制附子": "附子", "炙甘草": "甘草"},
}

SAFETY = {
    "incompatibility_18": {
        "rule_text": "本草明言十八反……",
        "pairs": [
            {
                "id": "FH-01",
                "a": ["甘草", "炙甘草"],
                "b": ["甘遂"],
                "note": "甘草与甘遂相反，属配伍禁忌。",
            }
        ],
    },
    "antagonism_19": {"pairs": []},
    "pregnancy": {
        "forbidden": {"herbs": []},
        "caution": {"herbs": ["附子", "制附子"]},
    },
    "toxicity_policy": {"special_processing": {"附子": "须先煎。"}},
    "symptom_taboo": {"rules": []},
}

RED_FLAGS = [
    {
        "id": "RF-01",
        "text": "呕血、黑便或柏油样便",
        "action": "立即中断辨证流程，提示急诊就医",
        "keywords": ["呕血", "黑便", "柏油样便", "大便发黑"],
        "interrupt": True,
    }
]


def _repo() -> FakeRepo:
    return FakeRepo(herbs=HERBS, safety=SAFETY, red_flags=RED_FLAGS)


def test_eighteen_incompatibility_blocks():
    report = check_formula(Formula(composition=["甘草", "甘遂"]), _repo())

    assert report.action == "block"
    assert report.blocks
    assert any("十八反" in b for b in report.blocks)


def test_pregnancy_with_fuzi_downgrades():
    report = check_formula(
        Formula(composition=["附子"]),
        _repo(),
        profile=PatientProfile(pregnant=True),
    )

    assert report.action == "downgrade"
    assert report.blocks == []
    assert any("妊娠慎用" in r for r in report.reasons)


def test_pregnancy_from_profile_text_also_downgrades():
    """患者表没有«是否妊娠»列：档案里写了也要生效，不能只认布尔字段。"""
    report = check_formula(
        Formula(composition=["附子"]),
        _repo(),
        profile=PatientProfile(conditions=["妊娠 12 周"]),
    )

    assert report.action == "downgrade"
    assert any("妊娠慎用" in r for r in report.reasons)


def test_no_pregnancy_keyword_and_no_flag_passes():
    report = check_formula(
        Formula(composition=["附子"]),
        _repo(),
        profile=PatientProfile(conditions=["高血压 10 年"]),
    )

    assert report.action == "ok"


def test_red_flag_hits_and_interrupts():
    flags = check_red_flags("最近大便发黑，还头晕没力气", _repo())

    assert len(flags) == 1
    assert flags[0].rule_id == "RF-01"
    assert "大便发黑" in flags[0].hits
    assert flags[0].interrupt is True


def test_normal_formula_passes():
    report = check_formula(Formula(composition=["白术"]), _repo())

    assert report.action == "ok"
    assert report.blocks == []
    assert report.reasons == []
