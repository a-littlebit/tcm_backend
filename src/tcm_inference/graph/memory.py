"""内存知识仓储：直接从发布包读取 JSON，供单测与离线回放使用。

接口与 ``Neo4jRepository`` 一致。``herbs`` 文档按导入图谱的规则去掉
``name_resolution``（13k 别名不进 Meta），归一结果只经 ``resolve_herb`` 暴露。
"""

from __future__ import annotations

import json
import re
from functools import cached_property
from pathlib import Path

from tcm_inference.bundle import load_bundle

from .repository import build_pattern_list, build_term_index

META_FILES = {
    "l1": "knowledge/l1_symptoms.json",
    "syndromes": "knowledge/syndromes.json",
    "safety": "knowledge/safety_rules.json",
    "herbs": "knowledge/herb_properties.json",
    "expansions": "knowledge/colloquial_expansions.json",
    "patterns": "knowledge/symptom_patterns.json",
    "function_map": "knowledge/syndrome_function_map.json",
    "treatment_lexemes": "knowledge/treatment_lexemes.json",
}


class InMemoryRepository:
    """``KnowledgeRepository`` 的发布包实现。"""

    def __init__(self, root: str | Path):
        bundle = load_bundle(root)
        self._bundle_version = bundle.version

        meta: dict[str, dict] = {}
        for key, rel in META_FILES.items():
            meta[key] = json.loads(bundle.path(rel).read_text(encoding="utf-8"))

        # 与 etl.snapshot 一致：name_resolution 不进 Meta，单独留给 resolve_herb。
        herbs_doc = meta["herbs"]
        self._name_resolution = dict(herbs_doc.get("name_resolution") or {})
        meta["herbs"] = {k: v for k, v in herbs_doc.items() if k != "name_resolution"}

        self._meta = meta

    # ---- Meta 与文档 ----
    def meta(self, key: str) -> dict:
        try:
            return self._meta[key]
        except KeyError:
            raise KeyError(f"未知的 Meta key: {key!r}") from None

    def bundle_version(self) -> str:
        return self._bundle_version

    def l1(self) -> dict:
        return self.meta("l1")

    def syndromes(self) -> list[dict]:
        return self.meta("syndromes")["syndromes"]

    def syndrome(self, syndrome_id: str) -> dict:
        try:
            return self._syndrome_index[syndrome_id]
        except KeyError:
            raise KeyError(f"未知证型: {syndrome_id!r}") from None

    def atoms(self) -> dict[str, dict]:
        return self._atom_index

    def atom(self, atom_id: str) -> dict:
        try:
            return self._atom_index[atom_id]
        except KeyError:
            raise KeyError(f"未知原子: {atom_id!r}") from None

    def formulas_for(self, syndrome_id: str) -> list[dict]:
        return [
            f for f in self.syndrome(syndrome_id).get("formulas") or []
            if f.get("type") == "汤剂"
        ]

    def herbs(self) -> dict:
        return self.meta("herbs")

    def safety(self) -> dict:
        return self.meta("safety")

    def expansions(self) -> dict[str, list[str]]:
        return self.meta("expansions").get("atoms") or {}

    def patterns(self) -> list[dict]:
        return self.meta("patterns").get("patterns") or []

    def function_map(self) -> dict:
        return self.meta("function_map")

    def treatment_lexemes(self) -> dict:
        return self.meta("treatment_lexemes")

    # ---- 索引 ----
    @cached_property
    def _syndrome_index(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.syndromes()}

    @cached_property
    def _atom_index(self) -> dict[str, dict]:
        return {a["id"]: a for a in self.l1()["symptoms"]}

    @cached_property
    def _term_index(self) -> dict[str, list[tuple[str, float]]]:
        return build_term_index(self.l1(), self.expansions())

    @cached_property
    def _pattern_list(self) -> list[tuple[re.Pattern[str], str]]:
        return build_pattern_list(self.l1(), self.patterns())

    def term_index(self) -> dict[str, list[tuple[str, float]]]:
        return self._term_index

    def pattern_list(self) -> list[tuple[re.Pattern[str], str]]:
        return self._pattern_list

    # ---- 药材归一（内存索引）----
    @cached_property
    def _herb_index(self) -> dict[str, dict]:
        """名称/别名优先，``name_resolution`` 兜底，优先级与原型一致。"""
        idx: dict[str, dict] = {}
        herbs = self.herbs()["herbs"]
        for h in herbs:
            idx.setdefault(h["name"], h)
            for alias in h.get("aliases") or []:
                idx.setdefault(alias, h)
        for alias, canon in self._name_resolution.items():
            if alias in idx:
                continue
            rec = idx.get(canon)
            if rec is not None:
                idx[alias] = rec
        return idx

    def resolve_herb(self, name: str) -> str | None:
        rec = self._herb_index.get(name)
        return rec["name"] if rec else None
