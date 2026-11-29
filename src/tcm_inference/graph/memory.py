"""内存知识仓储：直接从发布包读取 JSON，供单测与离线回放使用。

接口与 ``Neo4jRepository`` 一致。``herbs`` 文档按导入图谱的规则去掉
``name_resolution``（13k 别名不进 Meta），归一结果只经 ``resolve_herb`` 暴露。
"""

from __future__ import annotations

import json
from functools import cached_property
from pathlib import Path

from tcm_inference.bundle import load_bundle


META_FILES = {
    "l1": "knowledge/l1_symptoms.json",
    "syndromes": "knowledge/syndromes.json",
    "safety": "knowledge/safety_rules.json",
    "herbs": "knowledge/herb_properties.json",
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

    def modifier_atoms(self) -> list[str]:
        return [aid for aid, rec in self._atom_index.items() if rec.get("modifier")]

    # ---- 协议新接口（下一步实现）----
    def atom_groups(self) -> dict[str, list[str]]:
        raise NotImplementedError

    def red_flags(self) -> list[dict]:
        raise NotImplementedError

    def herb_records(self, names: list[str]) -> dict[str, dict]:
        raise NotImplementedError

    def incompatible_pairs(self, herb_names: list[str]) -> list[dict]:
        raise NotImplementedError

    def taboo_rules(self, herb_names: list[str]) -> list[dict]:
        raise NotImplementedError

    # ---- 索引 ----
    @cached_property
    def _syndrome_index(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.syndromes()}

    @cached_property
    def _atom_index(self) -> dict[str, dict]:
        return {a["id"]: a for a in self.l1()["symptoms"]}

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
