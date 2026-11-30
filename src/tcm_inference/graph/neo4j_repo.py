"""Neo4j 知识仓储：知识全部从节点/边取，Meta 只剩 ``bundle_version``。

设计见设计文档 §3.6 / §5：``l1`` / ``syndromes`` / ``safety`` / ``herbs`` 四份
payload 已删除，证型、原子、指方由节点重建（嵌套结构在节点上是 JSON 文本），
安全数据由禁忌规则/红线/原子组节点与各条边提供。只有 ``resolve_herb`` 走按需
Cypher（13k 别名不预载）。

本机 Neo4j 4.2.1 注意事项：只协商到 Bolt 3，``session(database=...)`` 会抛
``ConfigurationError``，因此固定用默认 ``session()``；且旧格式 bookmark 在同一
session 连跑会触发 ``InvalidBookmark``，所以每条语句独立开 session。
"""

from __future__ import annotations

import json
from functools import cached_property
from typing import Any

from neo4j import GraphDatabase

from tcm_inference.config import Settings

# Meta 终态：只保留版本号，知识本体在节点与边上。
META_KEYS = ("bundle_version",)

VERSION_QUERY = "MATCH (m:TCM_Meta {key: 'bundle_version'}) RETURN m.payload AS payload"

# 证型顺序参与候选排序（诊断按 ``repo.syndromes()`` 顺序遍历），显式按 id 排。
SYNDROMES_QUERY = "MATCH (s:TCM_Syndrome) RETURN s {.*} AS row ORDER BY s.syndrome_id"

# 原子顺序是短清单的「KB 顺序」，导入时落在 ordinal 上。
ATOMS_QUERY = "MATCH (a:TCM_Atom) RETURN a {.*} AS row ORDER BY a.ordinal"

# 同一证型内证据/推荐等级并列时，首选由书写顺序决定（附子理中汤 vs 四君子汤）。
FORMULAS_FOR_QUERY = """
    MATCH (:TCM_Syndrome {syndrome_id: $sid})-[:TCM_RECOMMENDS]->(g:TCM_GuideFormula)
    WHERE coalesce(g.type, '') = '汤剂'
    RETURN g {.*} AS row
    ORDER BY g.ordinal
"""

RESOLVE_HERB_QUERY = """
    MATCH (h:TCM_Herb)
    WHERE h.name = $name OR $name IN coalesce(h.aliases, [])
    RETURN h.name AS name
    LIMIT 1
"""

# 同名药材优先于「把该写法当别名」的药材：半夏 既是自己的规范名，又是姜半夏/
# 清半夏的别名；不排序的话返回哪一条取决于存储顺序，会和内存仓给出不同的药材。
HERB_RECORDS_QUERY = """
    UNWIND $names AS n
    MATCH (h:TCM_Herb)
    WHERE h.stub IS NULL AND (h.name = n OR n IN coalesce(h.aliases, []))
    WITH n, h
    ORDER BY (h.name = n) DESC, h.name ASC
    RETURN n AS raw, h.name AS name, h.is_toxic AS is_toxic,
           h.toxicity_level AS toxicity_level, h.toxicity_labels AS toxicity_labels,
           h.pregnancy AS pregnancy, h.processing AS processing
"""

INCOMPATIBLE_QUERY = """
    UNWIND $names AS a_name
    MATCH (a:TCM_Herb {name: a_name})-[r:TCM_INCOMPATIBLE_WITH|TCM_ANTAGONIZES]->(b:TCM_Herb)
    WHERE b.name IN $names
    RETURN a.name AS a, b.name AS b, r.rule_id AS rule_id,
           coalesce(r.note, '') AS note, type(r) AS rel
"""

TABOO_RULES_QUERY = """
    UNWIND $names AS n
    MATCH (r:TCM_TabooRule)-[:TCM_FORBIDS]->(h:TCM_Herb {name: n})
    WITH DISTINCT r
    OPTIONAL MATCH (r)-[:TCM_TRIGGERED_BY]->(t)
    WITH r, collect(coalesce(t.atom_id, t.syndrome_id)) AS triggers
    MATCH (r)-[:TCM_FORBIDS]->(f:TCM_Herb)
    RETURN r.rule_id AS rule_id, r.trigger_type AS trigger_type,
           r.normalized AS normalized, r.rationale AS rationale,
           r.superseded_by AS superseded_by, triggers,
           collect(DISTINCT f.name) AS forbidden
"""

RED_FLAG_QUERY = """
    MATCH (r:TCM_RedFlag)
    RETURN r.rule_id AS rule_id, r.text AS text, r.action AS action,
           r.keywords AS keywords, r.interrupt AS interrupt, r.except AS except,
           r.src AS src
    ORDER BY r.rule_id
"""

ATOM_GROUPS_QUERY = """
    MATCH (g:TCM_AtomGroup)-[:TCM_GROUPS]->(a:TCM_Atom)
    RETURN g.group_id AS group_id, a.atom_id AS atom_id
"""

PAIR_KINDS = {
    "TCM_INCOMPATIBLE_WITH": "十八反",
    "TCM_ANTAGONIZES": "十九畏",
}


def _loads(value: Any, default: Any) -> Any:
    """节点上的嵌套结构是 JSON 文本；已是 list/dict 时原样返回。"""
    if value is None or value == "":
        return default
    if isinstance(value, (list, dict)):
        return value
    return json.loads(value)


def _as_bool(value: Any, default: bool = True) -> bool:
    """``enabled`` 导入时按原值存成字符串（"True"/"False"），不能直接当布尔用。"""
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes")
    return bool(value)


def _syndrome_from_node(row: dict) -> dict:
    out = {
        "id": row["syndrome_id"],
        "name": row["name"],
        "treatment_principle": row.get("treatment_principle") or "",
        "primary": _loads(row.get("primary"), []),
        "secondary": _loads(row.get("secondary"), []),
        "tongue": _loads(row.get("tongue"), {}),
        "pulse": _loads(row.get("pulse"), {}),
        "sources": _loads(row.get("sources"), []),
        "treatment": list(row.get("treatment") or []),
        "manifestations": list(row.get("manifestations") or []),
        "anchors": list(row.get("anchors") or []),
        "exclude": list(row.get("exclude") or []),
    }
    # 只有少数证型覆盖默认门槛；无覆盖时不加键，与包内结构一致。
    if row.get("gate"):
        out["gate"] = _loads(row["gate"], {})
    return out


def _atom_from_node(row: dict) -> dict:
    rec = {k: v for k, v in row.items() if k not in ("atom_id", "ordinal")}
    rec["id"] = row["atom_id"]
    return rec


def _formula_from_node(row: dict) -> dict:
    return {
        "name": row["name"],
        "type": row.get("type") or "",
        "evidence": row.get("evidence") or "",
        "strength": row.get("strength") or "",
        "composition": list(_loads(row.get("composition"), [])),
        "modifications": list(_loads(row.get("modifications"), [])),
        "dosage": row.get("dosage") or "",
        "course": row.get("course") or "",
        "safety_note": row.get("safety_note") or "",
        "src": row.get("src") or "",
        "enabled": _as_bool(row.get("enabled")),
    }


class Neo4jRepository:
    """``KnowledgeRepository`` 的图谱实现。"""

    def __init__(self, settings: Settings):
        self._driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
        )
        try:
            self._bundle_version = self._load_version()
        except Exception:
            self._driver.close()
            raise

    # ---- 连接与读取 ----
    def close(self) -> None:
        self._driver.close()

    def _read(self, query: str, **params) -> list:
        # 每条语句独立 session：规避 4.2.1 旧 bookmark 在同 session 复用报错。
        with self._driver.session() as session:
            return list(session.run(query, **params))

    def _load_version(self) -> str:
        rows = self._read(VERSION_QUERY)
        if not rows:
            raise RuntimeError("图谱缺少 TCM_Meta(key='bundle_version')，请先导入发布包")
        try:
            version = json.loads(rows[0]["payload"]).get("version")
        except (TypeError, ValueError):
            version = None
        if not version:
            raise RuntimeError("TCM_Meta(bundle_version).payload 缺少 version")
        return str(version)

    @property
    def driver(self) -> Any:
        """底层 driver，仅供图谱预览复用；运行期推理一律走节点查询。"""
        return self._driver

    def bundle_version(self) -> str:
        return self._bundle_version

    # ---- 证型 / 原子 / 指方（由节点重建）----
    def syndromes(self) -> list[dict]:
        return self._syndrome_list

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
            _formula_from_node(row["row"])
            for row in self._read(FORMULAS_FOR_QUERY, sid=syndrome_id)
        ]

    # ---- 协议新接口 ----
    @cached_property
    def atom_groups(self) -> dict[str, list[str]]:
        groups: dict[str, list[str]] = {}
        for row in self._read(ATOM_GROUPS_QUERY):
            groups.setdefault(row["group_id"], []).append(row["atom_id"])
        return groups

    def red_flags(self) -> list[dict]:
        return [
            {
                "rule_id": row["rule_id"],
                "text": row["text"],
                "action": row["action"],
                "keywords": list(row["keywords"] or []),
                "interrupt": bool(row["interrupt"]),
                "except": list(row["except"] or []),
                "src": row["src"] or "",
            }
            for row in self._read(RED_FLAG_QUERY)
        ]

    def herb_records(self, names: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        # 查询已按「同名优先、别名按字典序」排好序：每个 raw 只需取第一行。
        for row in self._read(HERB_RECORDS_QUERY, names=list(names)):
            out.setdefault(row["raw"], {
                "name": row["name"],
                "is_toxic": bool(row["is_toxic"]),
                "toxicity_level": int(row["toxicity_level"] or 0),
                "toxicity_labels": list(row["toxicity_labels"] or []),
                "pregnancy": row["pregnancy"],
                "processing": row["processing"],
            })
        return out

    def incompatible_pairs(self, herb_names: list[str]) -> list[dict]:
        pairs: list[dict] = []
        seen: set[tuple[str, str, str]] = set()
        for row in self._read(INCOMPATIBLE_QUERY, names=list(herb_names)):
            key = (row["a"], row["b"], row["rel"])
            if key in seen:
                continue
            seen.add(key)
            pairs.append({
                "a": row["a"],
                "b": row["b"],
                "rule_id": row["rule_id"],
                "note": row["note"],
                "kind": PAIR_KINDS.get(row["rel"], row["rel"]),
            })
        return pairs

    def taboo_rules(self, herb_names: list[str]) -> list[dict]:
        rules: list[dict] = []
        for row in self._read(TABOO_RULES_QUERY, names=list(herb_names)):
            triggers = [
                {
                    "kind": "atom" if tid.startswith("L1-") else "syndrome",
                    "id": tid,
                }
                for tid in row["triggers"] if tid
            ]
            rules.append({
                "rule_id": row["rule_id"],
                "trigger_type": row["trigger_type"],
                "normalized": list(row["normalized"] or []),
                "rationale": row["rationale"] or "",
                "superseded_by": row["superseded_by"],
                "triggers": triggers,
                "forbidden": list(row["forbidden"]),
            })
        return rules

    # ---- 索引 ----
    @cached_property
    def _syndrome_list(self) -> list[dict]:
        return [_syndrome_from_node(r["row"]) for r in self._read(SYNDROMES_QUERY)]

    @cached_property
    def _syndrome_index(self) -> dict[str, dict]:
        return {s["id"]: s for s in self._syndrome_list}

    @cached_property
    def _atom_index(self) -> dict[str, dict]:
        return {
            r["row"]["atom_id"]: _atom_from_node(r["row"])
            for r in self._read(ATOMS_QUERY)
        }

    # ---- 药材归一（按需 Cypher）----
    def resolve_herb(self, name: str) -> str | None:
        rows = self._read(RESOLVE_HERB_QUERY, name=name)
        return rows[0]["name"] if rows else None
