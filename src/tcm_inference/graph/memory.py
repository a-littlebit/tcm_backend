"""内存知识仓储：直接从发布包读取 JSON，供单测与离线回放使用。

接口与 ``Neo4jRepository`` 一致，但这里的「图」就是包本身：不需要先导入 Neo4j，
只负责把包内 JSON 整理成与图仓相同的数据形状（``atoms()`` 带 ``modifier`` 标记、
``herb_records()`` 带妊娠/炮制）。版本号来自 ``manifest.json``；知识本体仍以
``knowledge/*.json`` 为唯一真相，本类不保存第二份副本。

``l1()`` 保留为离线装载器（直接读包内 l1 文档），``atoms()`` 建立在它之上——
比在内存里另造一套节点结构更简单，也不会和数据文件分叉。
"""

from __future__ import annotations

import json
from functools import cached_property
from pathlib import Path

from tcm_inference.bundle import load_bundle


SYNDROMES_FILE = "knowledge/syndromes.json"
L1_FILE = "knowledge/l1_symptoms.json"
HERBS_FILE = "knowledge/herb_properties.json"
SAFETY_FILE = "knowledge/safety_rules.json"
PATTERNS_FILE = "knowledge/symptom_patterns.json"


class InMemoryRepository:
    """``KnowledgeRepository`` 的发布包实现。"""

    def __init__(self, root: str | Path):
        bundle = load_bundle(root)
        self._bundle_version = bundle.version

        self._syn_doc = self._load(bundle, SYNDROMES_FILE)
        self._l1_doc = self._load(bundle, L1_FILE)
        self._safety_doc = self._load(bundle, SAFETY_FILE)
        self._patterns_doc = self._load(bundle, PATTERNS_FILE)

        # 与 etl.snapshot 一致：name_resolution 不进知识结构，单独留给 resolve_herb。
        herbs_doc = self._load(bundle, HERBS_FILE)
        self._name_resolution = dict(herbs_doc.get("name_resolution") or {})
        self._herbs_doc = {k: v for k, v in herbs_doc.items() if k != "name_resolution"}

        # 妊娠分级与炮制要求在图上是 Herb 节点属性；内存仓按同一口径（name_resolution
        # 归一后的规范名）算一次，挂到 _herb_index 记录上。
        preg = self._safety_doc.get("pregnancy") or {}
        res = self._name_resolution
        self._preg_forbidden = {
            res.get(h, h) for h in (preg.get("forbidden") or {}).get("herbs") or []
        }
        self._preg_caution = {
            res.get(h, h) for h in (preg.get("caution") or {}).get("herbs") or []
        }
        self._processing = dict(
            (self._safety_doc.get("toxicity_policy") or {}).get("special_processing") or {}
        )

    @staticmethod
    def _load(bundle, rel: str) -> dict:
        return json.loads(bundle.path(rel).read_text(encoding="utf-8"))

    def bundle_version(self) -> str:
        return self._bundle_version

    # ---- 离线装载器 ----
    def l1(self) -> dict:
        """包内 l1 文档原样返回；``atoms()`` 与短清单都从这里派生。"""
        return self._l1_doc

    # ---- 证型 / 原子 / 指方 ----
    def syndromes(self) -> list[dict]:
        return self._syn_doc["syndromes"]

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

    # ---- 协议新接口 ----
    @cached_property
    def atom_groups(self) -> dict[str, list[str]]:
        atoms = self._atom_index
        groups: dict[str, list[str]] = {}
        for group_id, g in (self._syn_doc.get("groups") or {}).items():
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
            for rf in self._syn_doc.get("red_flags") or []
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
            for pair in (self._safety_doc.get(section) or {}).get("pairs") or []:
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
        for rule in (self._safety_doc.get("symptom_taboo") or {}).get("rules") or []:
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
    def _modifier_ids(self) -> set[str]:
        """修饰原子：l1 自带 patterns 的 + symptom_patterns 补充的（与 snapshot 同口径）。"""
        ids = {a["id"] for a in self._l1_doc["symptoms"] if a.get("patterns")}
        ids |= {p["atom"] for p in self._patterns_doc.get("patterns") or []}
        return ids

    @cached_property
    def _atom_index(self) -> dict[str, dict]:
        return {
            a["id"]: {**a, "modifier": a["id"] in self._modifier_ids}
            for a in self._l1_doc["symptoms"]
        }

    # ---- 药材归一（内存索引）----
    @cached_property
    def _herb_names(self) -> tuple[str, ...]:
        return tuple(h["name"] for h in self._herbs_doc["herbs"])

    @cached_property
    def _alias_owners(self) -> dict[str, set[str]]:
        """写法 -> 以它为别名的药材规范名（含 ``name_resolution`` 的映射键）。"""
        known = set(self._herb_names)
        owners: dict[str, set[str]] = {}
        for h in self._herbs_doc["herbs"]:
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
        herbs = self._herbs_doc["herbs"]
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
