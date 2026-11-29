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

        # 妊娠分级与炮制要求不进 Meta，导入图时是 Herb 节点属性；内存仓按同一
        # 口径（name_resolution 归一后的规范名）算一次，挂到 _herb_index 记录上。
        safety = meta["safety"]
        preg = safety.get("pregnancy") or {}
        res = self._name_resolution
        self._preg_forbidden = {
            res.get(h, h) for h in (preg.get("forbidden") or {}).get("herbs") or []
        }
        self._preg_caution = {
            res.get(h, h) for h in (preg.get("caution") or {}).get("herbs") or []
        }
        self._processing = dict(
            (safety.get("toxicity_policy") or {}).get("special_processing") or {}
        )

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

    # ---- 协议新接口 ----
    def atom_groups(self) -> dict[str, list[str]]:
        atoms = self._atom_index
        groups: dict[str, list[str]] = {}
        for group_id, g in (self.meta("syndromes").get("groups") or {}).items():
            members = [aid for aid in g.get("atoms") or [] if aid in atoms]
            if members:
                groups[group_id] = members
        return groups

    def red_flags(self) -> list[dict]:
        return [
            {
                "rule_id": rf["id"],
                "text": rf["text"],
                "action": rf["action"],
                "keywords": list(rf.get("keywords") or []),
                "interrupt": bool(rf.get("interrupt", True)),
                "except": list(rf.get("except") or []),
                "src": rf.get("src", ""),
            }
            for rf in self.meta("syndromes").get("red_flags") or []
        ]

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
                "pregnancy": rec.get("pregnancy"),
                "processing": rec.get("processing"),
            }
        return out

    def incompatible_pairs(self, herb_names: list[str]) -> list[dict]:
        target = set(herb_names)
        pairs: list[dict] = []
        for section, kind in (
            ("incompatibility_18", "十八反"),
            ("antagonism_19", "十九畏"),
        ):
            for pair in (self.meta("safety").get(section) or {}).get("pairs") or []:
                side_a = self._edge_side(pair.get("a") or [], target)
                side_b = self._edge_side(pair.get("b") or [], target)
                if side_a and side_b:
                    pairs.append({
                        "a": min(side_a),
                        "b": min(side_b),
                        "rule_id": pair.get("id", ""),
                        "note": pair.get("note", ""),
                        "kind": kind,
                    })
        return pairs

    def taboo_rules(self, herb_names: list[str]) -> list[dict]:
        target = set(herb_names)
        rules: list[dict] = []
        for rule in (self.meta("safety").get("symptom_taboo") or {}).get("rules") or []:
            forbidden = self._resolved_in(rule.get("herbs") or [], self._herb_index.keys())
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
                "superseded_by": "pregnancy" if rule["id"] == "TB-11" else None,
                "triggers": triggers,
                "forbidden": forbidden,
            })
        return rules

    def _resolved_in(self, names: list[str], pool) -> list[str]:
        """把书写名归一到规范名，只保留库里存在的（与图上的边一一对应）。"""
        known = pool
        out: list[str] = []
        for name in names:
            canon = self.resolve_herb(name) or name
            if canon in known and canon not in out:
                out.append(canon)
        return out

    def _edge_side(self, names: list[str], target: set[str]) -> set[str]:
        """配伍边的一侧：书写名 -> 图上可能连到的药材规范名。

        导入时 ``incompatible``/``antagonizes`` 是按「正名或别名」匹配 Herb 的，
        所以「瓜蒌子」这条规则也会连到把瓜蒌子当别名的「炒瓜蒌子」。内存仓必须
        用同一口径展开，否则库里查不到的名字会被当成命中（图仓没有对应节点），
        别名遮蔽的药材又会被漏掉（图仓有边）。
        """
        known = set(self._herb_names)
        out: set[str] = set()
        for name in names:
            if name in known:
                out.add(name)
            out |= self._alias_owners.get(name, set())
        return out & target

    # ---- 索引 ----
    @cached_property
    def _syndrome_index(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.syndromes()}

    @cached_property
    def _atom_index(self) -> dict[str, dict]:
        return {a["id"]: a for a in self.l1()["symptoms"]}

    # ---- 药材归一（内存索引）----
    @cached_property
    def _herb_names(self) -> tuple[str, ...]:
        return tuple(h["name"] for h in self.herbs()["herbs"])

    @cached_property
    def _alias_owners(self) -> dict[str, set[str]]:
        """写法 -> 以它为别名的药材规范名（含 ``name_resolution`` 的映射键）。"""
        known = set(self._herb_names)
        owners: dict[str, set[str]] = {}
        for h in self.herbs()["herbs"]:
            for alias in h.get("aliases") or []:
                owners.setdefault(alias, set()).add(h["name"])
        for alias, canon in self._name_resolution.items():
            if canon in known:
                owners.setdefault(alias, set()).add(canon)
        return owners

    @cached_property
    def _herb_index(self) -> dict[str, dict]:
        """名称/别名优先，``name_resolution`` 兜底，优先级与原型一致。

        两遍建索引：先占住全部规范名，再挂别名。否则「半夏」这种既是药材正名、
        又被姜半夏/清半夏当别名的写法，会按文件顺序被别名先占，与图仓（同名优先）
        给出不同的药材记录。
        """
        idx: dict[str, dict] = {}
        herbs = self.herbs()["herbs"]
        for h in herbs:
            idx.setdefault(h["name"], h)
        for h in sorted(herbs, key=lambda r: r["name"]):
            for alias in h.get("aliases") or []:
                idx.setdefault(alias, h)
        for alias, canon in self._name_resolution.items():
            if alias in idx:
                continue
            rec = idx.get(canon)
            if rec is not None:
                idx[alias] = rec
        for rec in idx.values():
            name = rec["name"]
            rec["pregnancy"] = (
                "forbidden" if name in self._preg_forbidden
                else "caution" if name in self._preg_caution
                else None
            )
            rec["processing"] = self._processing.get(name)
        return idx

    def resolve_herb(self, name: str) -> str | None:
        rec = self._herb_index.get(name)
        return rec["name"] if rec else None
