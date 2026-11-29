"""Neo4j 知识仓储：启动一次拉回 8 份 Meta，运行期只在内存查索引。

设计见设计文档 §5：词表不拆成节点，整份 payload 一次读取后本地建索引；只有
``resolve_herb`` 走按需 Cypher（13k 别名不预载）。

本机 Neo4j 4.2.1 注意事项：只协商到 Bolt 3，``session(database=...)`` 会抛
``ConfigurationError``，因此固定用默认 ``session()``；且旧格式 bookmark 在同一
session 连跑会触发 ``InvalidBookmark``，所以每条语句独立开 session。
"""

from __future__ import annotations

import json
from functools import cached_property

from neo4j import GraphDatabase

from tcm_inference.config import Settings


# 运行期必需的知识 Meta；另需一条 ``bundle_version``。
META_KEYS = ("l1", "syndromes", "safety", "herbs")

META_QUERY = "MATCH (m:TCM_Meta) RETURN m.key AS key, m.payload AS payload"

MODIFIER_ATOMS_QUERY = """
    MATCH (a:TCM_Atom)
    WHERE a.modifier = true
    RETURN a.atom_id AS atom_id
    ORDER BY a.atom_id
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
"""

ATOM_GROUPS_QUERY = """
    MATCH (g:TCM_AtomGroup)-[:TCM_GROUPS]->(a:TCM_Atom)
    RETURN g.group_id AS group_id, a.atom_id AS atom_id
"""

PAIR_KINDS = {
    "TCM_INCOMPATIBLE_WITH": "十八反",
    "TCM_ANTAGONIZES": "十九畏",
}


class Neo4jRepository:
    """``KnowledgeRepository`` 的图谱实现。"""

    def __init__(self, settings: Settings):
        self._driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
        )
        try:
            meta, version = self._load_meta()
        except Exception:
            self._driver.close()
            raise
        self._meta = meta
        self._bundle_version = version

    # ---- 连接与读取 ----
    def close(self) -> None:
        self._driver.close()

    def _read(self, query: str, **params) -> list:
        # 每条语句独立 session：规避 4.2.1 旧 bookmark 在同 session 复用报错。
        with self._driver.session() as session:
            return list(session.run(query, **params))

    def _load_meta(self) -> tuple[dict[str, dict], str]:
        rows = self._read(META_QUERY)
        raw = {r["key"]: r["payload"] for r in rows}

        missing = set(META_KEYS) - raw.keys()
        if missing:
            raise RuntimeError(f"图谱 TCM_Meta 缺少 {sorted(missing)}，请先导入发布包")
        if "bundle_version" not in raw:
            raise RuntimeError("图谱缺少 TCM_Meta(key='bundle_version')，请先导入发布包")

        meta = {key: json.loads(raw[key]) for key in META_KEYS}
        version = json.loads(raw["bundle_version"]).get("version")
        if not version:
            raise RuntimeError("TCM_Meta(bundle_version).payload 缺少 version")
        return meta, str(version)

    # ---- Meta 与文档 ----
    def meta(self, key: str) -> dict:
        try:
            return self._meta[key]
        except KeyError:
            raise KeyError(f"未知的 Meta key: {key!r}") from None

    @property
    def driver(self) -> Any:
        """底层 driver，仅供图谱预览复用；运行期推理一律走内存索引。"""
        return self._driver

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
        # 指南方就是 syndromes payload 里的汤剂条目，与导入图谱的 GuideFormula 一致。
        return [
            f for f in self.syndrome(syndrome_id).get("formulas") or []
            if f.get("type") == "汤剂"
        ]

    def herbs(self) -> dict:
        return self.meta("herbs")

    def safety(self) -> dict:
        return self.meta("safety")

    def modifier_atoms(self) -> list[str]:
        # 修饰标记是原子节点上的布尔属性，见 etl/snapshot.py。
        return [row["atom_id"] for row in self._read(MODIFIER_ATOMS_QUERY)]

    # ---- 协议新接口 ----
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
    def _syndrome_index(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.syndromes()}

    @cached_property
    def _atom_index(self) -> dict[str, dict]:
        return {a["id"]: a for a in self.l1()["symptoms"]}

    # ---- 药材归一（按需 Cypher）----
    def resolve_herb(self, name: str) -> str | None:
        rows = self._read(RESOLVE_HERB_QUERY, name=name)
        return rows[0]["name"] if rows else None
