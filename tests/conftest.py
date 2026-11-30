"""流程测试的最小仓储。

只覆盖六个步骤用到的接口：L1 词表、证型判据、指南方、药材与安全规则。
数据刻意保持最小：S-01 寒热错杂是主要目标证型，S-02 脾胃虚寒用于验证排序；
两首都只含无禁忌药材，避免安全规则干扰流程断言。
"""

from __future__ import annotations

import pytest

from tcm_inference.steps.base import Deps


def _atom(atom_id: str, name: str, axis: str = "问诊",
          category: str = "脘腹", definition: str = "") -> dict:
    return {
        "id": atom_id,
        "name": name,
        "axis": axis,
        "category": category,
        "definition": definition or f"{name}的释义",
        "recognition_cap": 1.0,
    }


ATOMS = {
    "L1-S001": _atom("L1-S001", "胃脘隐痛"),
    "L1-S002": _atom("L1-S002", "喜温喜按"),
    "L1-S003": _atom("L1-S003", "口苦", "问诊", "口腔"),
    "L1-S004": _atom("L1-S004", "食欲不振", "问诊", "饮食"),
    "L1-S005": _atom("L1-S005", "大便溏薄", "问诊", "二便"),
    "L1-S006": _atom("L1-S006", "恶心呕吐"),
    "L1-S007": _atom("L1-S007", "脘腹痞满"),
    "L1-T001": _atom("L1-T001", "舌淡", "舌象", "舌色"),
    "L1-T002": _atom("L1-T002", "苔白", "舌象", "苔色"),
    "L1-T003": _atom("L1-T003", "脉沉弱", "脉象", "脉势"),
    "L1-P001": _atom("L1-P001", "脉弦", "脉象", "脉形"),
}

SYNDROMES = [
    {
        "id": "S-01",
        "name": "寒热错杂",
        "primary": [
            {"text": "胃脘痞满或疼痛",
             "alternatives": [{"atom": "L1-S007"}, {"atom": "L1-S001"}]},
            {"text": "喜温喜按", "alternatives": [{"atom": "L1-S002"}]},
            {"text": "口苦或口干", "alternatives": [{"atom": "L1-S003"}]},
        ],
        "secondary": [
            {"text": "食欲不振", "alternatives": [{"atom": "L1-S004"}]},
            {"text": "大便溏薄", "alternatives": [{"atom": "L1-S005"}]},
            {"text": "恶心呕吐", "alternatives": [{"atom": "L1-S006"}]},
        ],
        "tongue": {
            "color": {"text": "舌淡", "atoms": ["L1-T001"]},
            "coating": {"text": "苔白", "atoms": ["L1-T002"]},
        },
        "pulse": {"text": "脉沉弱", "atoms": ["L1-T003"]},
        "formulas": [
            {
                "name": "半夏泻心汤",
                "type": "汤剂",
                "enabled": True,
                "evidence": "Ⅰ级",
                "strength": "强推荐",
                "composition": ["半夏", "黄连", "黄芩", "干姜", "甘草", "大枣"],
                "dosage": "水煎服，日一剂",
                "course": "7 剂",
            }
        ],
    },
    {
        "id": "S-02",
        "name": "脾胃虚寒",
        "primary": [
            {"text": "胃脘隐痛", "alternatives": [{"atom": "L1-S001"}]},
            {"text": "喜温喜按", "alternatives": [{"atom": "L1-S002"}]},
        ],
        "secondary": [
            {"text": "食欲不振", "alternatives": [{"atom": "L1-S004"}]},
            {"text": "大便溏薄", "alternatives": [{"atom": "L1-S005"}]},
        ],
        "tongue": {
            "color": {"text": "舌淡", "atoms": ["L1-T001"]},
            "coating": {"text": "苔白", "atoms": ["L1-T002"]},
        },
        "pulse": {"text": "脉沉弱", "atoms": ["L1-T003"]},
        # 次症门槛抬高，保证完整病例下 S-01 稳定排第一。
        "gate": {"min_primary": 2, "min_secondary": 3},
        "formulas": [
            {
                "name": "理中汤",
                "type": "汤剂",
                "enabled": True,
                "evidence": "Ⅱ级",
                "strength": "强推荐",
                "composition": ["人参", "干姜", "甘草"],
                "dosage": "水煎服，日一剂",
                "course": "7 剂",
            }
        ],
    },
]

HERBS = {
    "herbs": [
        {"name": "半夏", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {"name": "黄连", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {"name": "黄芩", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {"name": "干姜", "aliases": ["炮姜"], "is_toxic": False, "toxicity_level": 0},
        {"name": "甘草", "aliases": ["炙甘草"], "is_toxic": False, "toxicity_level": 0},
        {"name": "大枣", "aliases": [], "is_toxic": False, "toxicity_level": 0},
        {"name": "人参", "aliases": [], "is_toxic": False, "toxicity_level": 0},
    ],
    "name_resolution": {},
}

SAFETY = {
    "incompatibility_18": {"pairs": []},
    "antagonism_19": {"pairs": []},
    "pregnancy": {"forbidden": {}, "caution": {}},
    "toxicity_policy": {},
    "symptom_taboo": {"rules": []},
}


class FakeRepo:
    def __init__(self) -> None:
        self._syndromes = SYNDROMES
        self._atoms = ATOMS
        self._herb_index: dict[str, dict] = {}
        for h in HERBS["herbs"]:
            self._herb_index[h["name"]] = h
            for alias in h.get("aliases") or []:
                self._herb_index[alias] = h

    def meta(self, key: str) -> dict:
        if key == "syndromes":
            return {"syndromes": self._syndromes, "groups": {}, "red_flags": []}
        if key == "herbs":
            return HERBS
        if key == "safety":
            return SAFETY
        if key == "l1":
            return {"symptoms": list(self._atoms.values())}
        raise KeyError(key)

    def bundle_version(self) -> str:
        return "test"

    def l1(self) -> dict:
        return self.meta("l1")

    def syndromes(self) -> list[dict]:
        return self._syndromes

    def syndrome(self, syndrome_id: str) -> dict:
        return next(s for s in self._syndromes if s["id"] == syndrome_id)

    def atoms(self) -> dict[str, dict]:
        return self._atoms

    def atom(self, atom_id: str) -> dict:
        return self._atoms[atom_id]

    def formulas_for(self, syndrome_id: str) -> list[dict]:
        return [f for f in self.syndrome(syndrome_id).get("formulas") or []
                if f.get("type") == "汤剂"]

    def herbs(self) -> dict:
        return HERBS

    def safety(self) -> dict:
        return SAFETY

    # ---- 新协议：只出数据形状，判定留在调用方 ----
    @property
    def atom_groups(self) -> dict[str, list[str]]:
        return {}

    def red_flags(self) -> list[dict]:
        return []

    def herb_records(self, names: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        for raw in names:
            rec = self._herb_index.get(raw)
            if rec is None:
                continue
            out[raw] = {
                "name": rec["name"],
                "is_toxic": bool(rec.get("is_toxic")),
                "toxicity_level": int(rec.get("toxicity_level") or 0),
                "toxicity_labels": list(rec.get("toxicity_labels") or []),
                "pregnancy": None,
                "processing": None,
            }
        return out

    def incompatible_pairs(self, herb_names: list[str]) -> list[dict]:
        return []

    def taboo_rules(self, herb_names: list[str]) -> list[dict]:
        return []

    def patterns(self) -> list[dict]:
        return []

    def modifier_atoms(self) -> list[str]:
        return []

    def resolve_herb(self, name: str) -> str | None:
        rec = self._herb_index.get(name)
        return rec["name"] if rec else None


@pytest.fixture
def fake_repo() -> FakeRepo:
    return FakeRepo()


@pytest.fixture
def fake_deps(fake_repo: FakeRepo) -> Deps:
    return Deps(repo=fake_repo)
