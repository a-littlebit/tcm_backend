"""方剂安全校验（safety）的机制锁定。

规则数据全部由最小 FakeRepo 内联提供，不读知识文件、不依赖发布包。
FakeRepo 只实现图仓的数据形状接口（``herb_records`` / ``incompatible_pairs`` /
``taboo_rules`` / ``red_flags`` / ``atom_groups``），与真实实现同构：

- ``incompatible_pairs`` 返回的是**边**：同一条规则可能因方内多个写法而多行；
- ``taboo_rules`` 只返回禁药与方有交集的规则，触发信息在 ``triggers`` 里。

覆盖：十八反拦截、规则去重、note 兜底文案、妊娠分级、毒性分级、症状禁忌、
TB-11 由妊娠清单取代、未知 trigger_type 记 warn、库外名字保留字面、红旗命中。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from tcm_inference.safety import (
    PatientProfile,
    _canonical_names,
    _hit_names,
    check_formula,
    check_red_flags,
)


@dataclass
class Formula:
    name: str = "测试方"
    composition: list[str] = field(default_factory=list)


class FakeRepo:
    """只实现 safety 需要的新仓储方法。"""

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

        preg = safety.get("pregnancy") or {}
        self._preg_forbidden = {
            self._canon(h) for h in (preg.get("forbidden") or {}).get("herbs") or []
        }
        self._preg_caution = {
            self._canon(h) for h in (preg.get("caution") or {}).get("herbs") or []
        }
        self._processing = dict(
            (safety.get("toxicity_policy") or {}).get("special_processing") or {}
        )

    # ---- 新仓储接口 ----
    def herb_records(self, names: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for raw in names:
            rec = self._records.get(raw)
            if rec is None:
                continue
            name = rec["name"]
            out[raw] = {
                "name": name,
                "is_toxic": bool(rec.get("is_toxic")),
                "toxicity_level": int(rec.get("toxicity_level") or 0),
                "toxicity_labels": list(rec.get("toxicity_labels") or []),
                "pregnancy": (
                    "forbidden" if name in self._preg_forbidden
                    else "caution" if name in self._preg_caution
                    else None
                ),
                "processing": self._processing.get(name),
            }
        return out

    def incompatible_pairs(self, names: list[str]) -> list[dict]:
        """按边返回：a 侧每个命中写法 × b 侧每个命中写法的组合。"""
        target = set(names)
        out: list[dict] = []
        for section, kind in (
            ("incompatibility_18", "十八反"),
            ("antagonism_19", "十九畏"),
        ):
            for pair in (self._safety.get(section) or {}).get("pairs") or []:
                left = [c for c in map(self._canon, pair.get("a") or []) if c in target]
                right = [c for c in map(self._canon, pair.get("b") or []) if c in target]
                for a in left:
                    for b in right:
                        out.append({
                            "a": a,
                            "b": b,
                            "rule_id": pair["id"],
                            "note": pair.get("note", ""),
                            "kind": kind,
                        })
        return out

    def taboo_rules(self, herb_names: list[str]) -> list[dict]:
        target = set(herb_names)
        known = {rec["name"] for rec in self._records.values()}
        rules: list[dict] = []
        for rule in (self._safety.get("symptom_taboo") or {}).get("rules") or []:
            forbidden = [
                c for c in map(self._canon, rule.get("herbs") or []) if c in known
            ]
            if not set(forbidden) & target:
                continue
            triggers = [
                {"kind": "atom", "id": aid} for aid in rule.get("l1_ids") or []
            ] + [
                {"kind": "syndrome", "id": sid}
                for sid in rule.get("syndrome_ids") or []
            ]
            rules.append({
                "rule_id": rule["id"],
                "trigger_type": rule["trigger_type"],
                "normalized": list(rule.get("normalized") or []),
                "rationale": rule.get("rationale", ""),
                "superseded_by": rule.get(
                    "superseded_by", "pregnancy" if rule["id"] == "TB-11" else None
                ),
                "triggers": triggers,
                "forbidden": forbidden,
            })
        return rules

    def red_flags(self) -> list[dict]:
        return [
            {
                "rule_id": rf["id"],
                "text": rf["text"],
                "action": rf["action"],
                "keywords": list(rf.get("keywords") or []),
                "interrupt": bool(rf.get("interrupt", True)),
                "except": list(rf.get("except") or []),
            }
            for rf in self._red_flags
        ]

    @property
    def atom_groups(self) -> dict[str, list[str]]:
        return {}

    # ---- 辅助 ----
    def _canon(self, name: str) -> str:
        rec = self._records.get(name)
        return rec["name"] if rec else name


HERBS = {
    "herbs": [
        {"name": "甘草", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {"name": "炙甘草", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {
            "name": "甘遂",
            "aliases": [],
            "is_toxic": True,
            "toxicity_level": 2,
            "toxicity_labels": ["有毒"],
        },
        {"name": "大戟", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {
            "name": "附子",
            "aliases": [],
            "is_toxic": True,
            "toxicity_level": 2,
            "toxicity_labels": ["有毒"],
        },
        {"name": "白术", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {"name": "黄连", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {"name": "三棱", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {
            "name": "马钱子",
            "aliases": [],
            "is_toxic": True,
            "toxicity_level": 3,
            "toxicity_labels": ["大毒"],
        },
    ],
    "name_resolution": {"制附子": "附子"},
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
            },
            # note 缺省：文案要退回「属十八反，禁止同方使用」的兜底
            {"id": "FH-02", "a": ["甘草"], "b": ["大戟"], "note": ""},
        ],
    },
    "antagonism_19": {"pairs": []},
    "pregnancy": {
        "forbidden": {"herbs": ["三棱"]},
        "caution": {"herbs": ["附子", "制附子"]},
    },
    "toxicity_policy": {"special_processing": {"附子": "须先煎。"}},
    "symptom_taboo": {
        "rules": [
            {
                "id": "TB-10",
                "trigger_type": "symptom",
                "l1_ids": ["L1-S012"],
                "normalized": ["呕吐"],
                "herbs": ["黄连"],
                "rationale": "苦寒败胃。",
            },
            {
                "id": "TB-20",
                "trigger_type": "syndrome",
                "syndrome_ids": ["S-05"],
                "normalized": ["脾胃虚寒"],
                "herbs": ["黄连"],
                "rationale": "证型不符。",
            },
            {
                "id": "TB-21",
                "trigger_type": "profile",
                "normalized": ["高血压"],
                "herbs": ["黄连"],
                "rationale": "人群慎用。",
            },
            {
                "id": "TB-11",
                "trigger_type": "profile",
                "normalized": ["妊娠"],
                "herbs": ["附子"],
                "rationale": "妊娠用药另见清单。",
            },
            {
                "id": "TB-99",
                "trigger_type": "history",
                "normalized": ["胃病"],
                "herbs": ["大戟"],
                "rationale": "未知触发口径。",
            },
        ]
    },
}

RED_FLAGS = [
    {
        "id": "RF-01",
        "text": "呕血、黑便或柏油样便",
        "action": "立即中断辨证流程，提示急诊就医",
        "keywords": ["呕血", "黑便", "柏油样便", "大便发黑"],
        "interrupt": True,
    },
    {
        "id": "RF-10",
        "text": "发热",
        "action": "提示排查感染",
        "keywords": ["发热"],
        "interrupt": False,
        "except": ["五心烦热", "手心发热"],
    },
]


def _repo() -> FakeRepo:
    return FakeRepo(herbs=HERBS, safety=SAFETY, red_flags=RED_FLAGS)


# ---- 配伍禁忌 ----


def test_eighteen_incompatibility_blocks():
    report = check_formula(Formula(composition=["甘草", "甘遂"]), _repo())

    assert report.action == "block"
    assert report.blocks
    assert any("十八反" in b for b in report.blocks)


def test_same_rule_reported_once_even_with_multiple_writings():
    """甘草 / 炙甘草 同时入方时，图上 FH-01 有两条边，报告只能出一条。"""
    report = check_formula(Formula(composition=["甘草", "炙甘草", "甘遂"]), _repo())

    hits = [b for b in report.blocks if "FH-01" in b]
    assert len(hits) == 1
    assert "甘遂" in hits[0]


def test_missing_note_falls_back_to_default_wording():
    report = check_formula(Formula(composition=["甘草", "大戟"]), _repo())

    (block,) = report.blocks
    assert block.startswith("FH-02 十八反：")
    assert "甘草 与 大戟 属十八反，禁止同方使用" in block


# ---- 妊娠 ----


def test_pregnancy_with_fuzi_downgrades():
    report = check_formula(
        Formula(composition=["附子"]),
        _repo(),
        profile=PatientProfile(pregnant=True),
    )

    assert report.action == "downgrade"
    assert report.blocks == []
    assert any("妊娠慎用" in r for r in report.reasons)


def test_pregnancy_forbidden_blocks():
    report = check_formula(
        Formula(composition=["三棱"]),
        _repo(),
        profile=PatientProfile(pregnant=True),
    )

    assert report.action == "block"
    assert any("妊娠禁用" in b for b in report.blocks)


def test_pregnancy_from_profile_text_also_downgrades():
    """患者表没有«是否妊娠»列：档案里写了也要生效，不能只认布尔字段。"""
    report = check_formula(
        Formula(composition=["附子"]),
        _repo(),
        profile=PatientProfile(conditions=["妊娠 12 周"]),
    )

    assert report.action == "downgrade"
    assert any("妊娠慎用" in r for r in report.reasons)


def test_superseded_rule_is_skipped():
    """TB-11 已由妊娠清单取代，不能重复报告。"""
    report = check_formula(
        Formula(composition=["附子"]),
        _repo(),
        profile=PatientProfile(conditions=["妊娠 12 周"]),
    )

    assert not any("TB-11" in r for r in report.reasons)


# ---- 毒性 ----


def test_toxicity_level3_blocks_and_level2_warns():
    l3 = check_formula(Formula(composition=["马钱子"]), _repo())
    assert l3.action == "block"
    assert any("TOX-L3" in b for b in l3.blocks)

    l2 = check_formula(Formula(composition=["甘遂"]), _repo())
    assert l2.action == "ok"
    assert any("TOX-L2" in r for r in l2.reasons)


def test_special_processing_is_used_in_reason():
    report = check_formula(Formula(composition=["附子"]), _repo())

    assert any("须先煎。" in r for r in report.reasons)


# ---- 症状 / 证型 / 人群禁忌 ----


def test_symptom_taboo_downgrades_and_matches_wording():
    report = check_formula(
        Formula(composition=["黄连"]),
        _repo(),
        active_atoms={"L1-S012"},
    )

    assert report.action == "downgrade"
    assert (
        "TB-10 禁忌（symptom）：呕吐情况下不宜使用：黄连。苦寒败胃。"
        in report.reasons
    )


def test_syndrome_taboo_downgrades():
    report = check_formula(
        Formula(composition=["黄连"]),
        _repo(),
        syndrome_id="S-05",
    )

    assert any("TB-20" in r for r in report.reasons)


def test_profile_taboo_reads_conditions():
    report = check_formula(
        Formula(composition=["黄连"]),
        _repo(),
        profile=PatientProfile(conditions=["高血压 10 年"]),
    )

    assert any("TB-21" in r for r in report.reasons)


def test_unknown_trigger_type_is_reported_not_silently_skipped():
    report = check_formula(Formula(composition=["大戟"]), _repo())

    assert "TB-99 的 trigger_type=history 未识别，已跳过" in report.reasons


def test_out_of_db_herb_keeps_literal_name():
    """库外名字不丢弃：canon 用原名，禁忌比对也按字面。"""
    assert _canonical_names(["麻黄"], {}) == ["麻黄"]
    assert _hit_names(["麻黄"], {}, {"麻黄"}) == ["麻黄"]


def test_no_pregnancy_keyword_and_no_flag_passes():
    report = check_formula(
        Formula(composition=["附子"]),
        _repo(),
        profile=PatientProfile(conditions=["高血压 10 年"]),
    )

    assert report.action == "ok"


# ---- 红旗 ----


def test_red_flag_hits_and_interrupts():
    flags = check_red_flags("最近大便发黑，还头晕没力气", _repo())

    assert len(flags) == 1
    assert flags[0].rule_id == "RF-01"
    assert "大便发黑" in flags[0].hits
    assert flags[0].interrupt is True


def test_red_flag_except_phrase_is_respected():
    flags = check_red_flags("手足心热，五心烦热", _repo())

    assert flags == []


def test_normal_formula_passes():
    report = check_formula(Formula(composition=["白术"]), _repo())

    assert report.action == "ok"
    assert report.blocks == []
    assert report.reasons == []
