"""把发布包导入 Neo4j：节点/关系来自 ``etl.snapshot``，批量 UNWIND，按版本幂等。

    export TCM_BUNDLE_DIR=/path/to/bundle
    export TCM_NEO4J_PASSWORD=...
    uv run python -m etl.import_graph

导入会覆盖图中所有 ``TCM_`` 前缀标签（数据可由发布包重建）。同版本包重复执行直接跳过。
"""

from __future__ import annotations

import json
from typing import Any, Iterator

from neo4j import GraphDatabase

from etl.snapshot import build
from tcm_inference.bundle import Bundle, load_bundle
from tcm_inference.config import Settings

BATCH = 500

# 表名 -> (标签, 主键)
NODE_TABLES = {
    "syndrome": ("TCM_Syndrome", "syndrome_id"),
    "atom": ("TCM_Atom", "atom_id"),
    "herb": ("TCM_Herb", "name"),
    "formula": ("TCM_Formula", "formula_id"),
    "source": ("TCM_Source", "source_id"),
    "guide_formula": ("TCM_GuideFormula", "gf_id"),
    "taboo_rule": ("TCM_TabooRule", "rule_id"),
    "red_flag": ("TCM_RedFlag", "rule_id"),
    "atom_group": ("TCM_AtomGroup", "group_id"),
    "meta": ("TCM_Meta", "key"),
}

EDGE_QUERIES = {
    "contains": """
        UNWIND $rows AS row
        MATCH (f:TCM_Formula {formula_id: row.formula_id})
        MATCH (h:TCM_Herb {name: row.herb_name})
        MERGE (f)-[r:TCM_CONTAINS]->(h)
        SET r.raw_name = row.raw_name
    """,
    "sourced_from": """
        UNWIND $rows AS row
        MATCH (f:TCM_Formula {formula_id: row.formula_id})
        MATCH (s:TCM_Source {source_id: row.source_id})
        MERGE (f)-[:TCM_SOURCED_FROM]->(s)
    """,
    "matches": """
        UNWIND $rows AS row
        MATCH (s:TCM_Syndrome {syndrome_id: row.syndrome_id})
        MATCH (f:TCM_Formula {formula_id: row.formula_id})
        MERGE (s)-[m:TCM_MATCHES]->(f)
        SET m.rank=row.rank, m.sem=row.sem, m.lex=row.lex, m.comp=row.comp,
            m.auth=row.auth, m.total=row.total, m.reasons=row.reasons,
            m.name=row.name, m.function=row.function,
            m.composition=row.composition, m.source=row.source,
            m.usage=row.usage, m.authority=row.authority,
            m.evidence=row.evidence
    """,
    "candidates": """
        UNWIND $rows AS row
        MATCH (s:TCM_Syndrome {syndrome_id: row.syndrome_id})
        MATCH (f:TCM_Formula {formula_id: row.formula_id})
        MERGE (s)-[c:TCM_CANDIDATE_FOR]->(f)
        SET c.rank=row.rank, c.total=row.total, c.name=row.name,
            c.function=row.function, c.composition=row.composition,
            c.source=row.source, c.usage=row.usage,
            c.authority=row.authority, c.reasons=row.reasons,
            c.sem=row.sem, c.lex=row.lex, c.comp=row.comp,
            c.auth=row.auth, c.evidence=row.evidence
    """,
    "criterion": """
        UNWIND $rows AS row
        MATCH (s:TCM_Syndrome {syndrome_id: row.syndrome_id})
        MATCH (a:TCM_Atom {atom_id: row.atom_id})
        MERGE (s)-[r:TCM_HAS_CRITERION]->(a)
        SET r.no=row.no, r.tier=row.tier, r.src=row.src,
            r.alternatives=row.alternatives, r.modifiers=row.modifiers
    """,
    "recommends": """
        UNWIND $rows AS row
        MATCH (s:TCM_Syndrome {syndrome_id: row.syndrome_id})
        MATCH (g:TCM_GuideFormula {gf_id: row.gf_id})
        MERGE (s)-[:TCM_RECOMMENDS]->(g)
    """,
    "incompatible": """
        UNWIND $rows AS row
        MATCH (a:TCM_Herb) WHERE a.name = row.herb_a OR row.herb_a IN a.aliases
        MATCH (b:TCM_Herb) WHERE b.name = row.herb_b OR row.herb_b IN b.aliases
        MERGE (a)-[r:TCM_INCOMPATIBLE_WITH]->(b)
        SET r.rule_id = row.rule_id, r.note = row.note, r.group = row.group
    """,
    "antagonizes": """
        UNWIND $rows AS row
        MATCH (a:TCM_Herb) WHERE a.name = row.herb_a OR row.herb_a IN a.aliases
        MATCH (b:TCM_Herb) WHERE b.name = row.herb_b OR row.herb_b IN b.aliases
        MERGE (a)-[r:TCM_ANTAGONIZES]->(b)
        SET r.rule_id = row.rule_id, r.note = row.note, r.group = row.group
    """,
    # 规则里的药材名是原始写法（如「代赭石」），要靠别名才能连回 Herb 节点。
    # 先按规范名精确匹配；只有库里没有同名药材时才退回别名——否则「何首乌」
    # 会同时命中 何首乌 与 制何首乌（后者把前者当别名），多出一条重复语义的边。
    "forbids": """
        UNWIND $rows AS row
        MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
        OPTIONAL MATCH (exact:TCM_Herb {name: row.herb})
        WITH r, row, exact
        MATCH (h:TCM_Herb)
        WHERE (exact IS NOT NULL AND h = exact)
           OR (exact IS NULL AND (h.name = row.herb OR row.herb IN coalesce(h.aliases, [])))
        MERGE (r)-[:TCM_FORBIDS]->(h)
    """,
    "triggered_atom": """
        UNWIND $rows AS row
        MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
        MATCH (a:TCM_Atom {atom_id: row.atom_id})
        MERGE (r)-[:TCM_TRIGGERED_BY]->(a)
    """,
    "triggered_syndrome": """
        UNWIND $rows AS row
        MATCH (r:TCM_TabooRule {rule_id: row.rule_id})
        MATCH (s:TCM_Syndrome {syndrome_id: row.syndrome_id})
        MERGE (r)-[:TCM_TRIGGERED_BY]->(s)
    """,
    "groups": """
        UNWIND $rows AS row
        MATCH (g:TCM_AtomGroup {group_id: row.group_id})
        MATCH (a:TCM_Atom {atom_id: row.atom_id})
        MERGE (g)-[:TCM_GROUPS]->(a)
    """,
}

CONSTRAINTS = [
    "CREATE CONSTRAINT tcm_formula_id IF NOT EXISTS ON (f:TCM_Formula) ASSERT f.formula_id IS UNIQUE",
    "CREATE CONSTRAINT tcm_herb_name IF NOT EXISTS ON (h:TCM_Herb) ASSERT h.name IS UNIQUE",
    "CREATE CONSTRAINT tcm_atom_id IF NOT EXISTS ON (a:TCM_Atom) ASSERT a.atom_id IS UNIQUE",
    "CREATE CONSTRAINT tcm_syndrome_id IF NOT EXISTS ON (s:TCM_Syndrome) ASSERT s.syndrome_id IS UNIQUE",
    "CREATE CONSTRAINT tcm_source_id IF NOT EXISTS ON (s:TCM_Source) ASSERT s.source_id IS UNIQUE",
    "CREATE INDEX tcm_herb_aliases IF NOT EXISTS FOR (h:TCM_Herb) ON (h.aliases)",
]

COUNT_QUERIES = {
    "atoms": "MATCH (n:TCM_Atom) RETURN count(n) AS c",
    "syndromes": "MATCH (n:TCM_Syndrome) RETURN count(n) AS c",
    "herbs": "MATCH (n:TCM_Herb) RETURN count(n) AS c",
    "formulas": "MATCH (n:TCM_Formula) RETURN count(n) AS c",
    "sources": "MATCH (n:TCM_Source) RETURN count(n) AS c",
    "guide_formulas": "MATCH (n:TCM_GuideFormula) RETURN count(n) AS c",
    "metas": "MATCH (n:TCM_Meta) RETURN count(n) AS c",
}


def _clean(value: Any) -> Any:
    """Neo4j 属性不接受嵌套 map；list-of-scalars 保留，其余序列化为 JSON 文本。"""
    if isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    if isinstance(value, list):
        if all(not isinstance(x, (dict, list)) for x in value):
            return value
        return json.dumps(value, ensure_ascii=False, sort_keys=True)
    return value


def _batched(rows: list[dict]) -> Iterator[list[dict]]:
    for i in range(0, len(rows), BATCH):
        yield [{k: _clean(v) for k, v in row.items()} for row in rows[i:i + BATCH]]


class _Db:
    """每条语句独立 session。

    Neo4j 4.2.1 返回旧格式 bookmark（FB:...），driver 6.x 在同一 session 连续
    自动提交事务时把它回传服务器会触发 InvalidBookmark；独立 session 可规避。
    """

    def __init__(self, settings: Settings):
        self._driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
        )

    def close(self) -> None:
        self._driver.close()

    def run(self, query: str, **params) -> None:
        # 本机 4.2.1 只协商到 Bolt 3，不支持按 database 选择；用服务端默认库（即 neo4j）。
        with self._driver.session() as s:
            s.run(query, **params).consume()

    def scalar(self, query: str, key: str = "c"):
        with self._driver.session() as s:
            rec = s.run(query).single()
        return rec[key] if rec else 0

    def names(self, query: str) -> list[str]:
        with self._driver.session() as s:
            return [rec["name"] for rec in s.run(query)]

    def counts(self) -> dict:
        return {name: self.scalar(q) for name, q in COUNT_QUERIES.items()}

    def bundle_version(self) -> str | None:
        payload = self.scalar(
            "MATCH (m:TCM_Meta {key: 'bundle_version'}) RETURN m.payload AS c LIMIT 1"
        )
        if not payload:
            return None
        try:
            return json.loads(payload).get("version")
        except (TypeError, ValueError):
            return None


def _clear(db: _Db) -> None:
    """清空整库：节点、关系、约束、索引。

    这台 Neo4j 只服务推理（镜像里也只该有一套图谱）。不做「按标签域清」：库里
    同时躺两套图谱时，浏览器里分不清谁是谁，镜像也会多带一份无关数据。整库清空
    的代价是「这个库不能跟别的项目共用」，这是明确的取舍。
    """
    while db.scalar("MATCH (n) RETURN count(n) AS c"):
        db.run("MATCH (n) WITH n LIMIT 10000 DETACH DELETE n")

    # 先约束后索引：删约束会连带删掉它背后的索引，顺序反了会报「索引不存在」。
    for name in _schema_names(db, "SHOW CONSTRAINTS", "CALL db.constraints()"):
        db.run(f"DROP CONSTRAINT `{name}` IF EXISTS")
    for name in _schema_names(db, "SHOW INDEXES", "CALL db.indexes()"):
        db.run(f"DROP INDEX `{name}` IF EXISTS")


def _schema_names(db: _Db, show: str, call: str) -> list[str]:
    """Neo4j 5 用 ``SHOW …``，4.2 只有 ``CALL db.…()``；两边列名都是 ``name``。"""
    try:
        return db.names(f"{show} YIELD name RETURN name")
    except Exception:  # noqa: BLE001  4.2 不认 SHOW，退回过程调用
        return db.names(f"{call} YIELD name RETURN name")


def _unresolved_forbidden(db: _Db, snap: dict) -> int:
    """规则里出现、但没能在图上连到 Herb 的药材条目数。

    forbids 行是「规则 × 药材」条目（当前 175 条、121 个不同名字）；同名药材
    常被多条规则同时引用（38 个名字出现两次），所以这里按条目计：没连上的
    27 条分布在 21 个库外写法上（另有「代赭石」靠别名连回）。若换成 distinct
    口径则是 121 − 100 = 21。
    """
    return len(snap["edges"]["forbids"]) - db.scalar(
        "MATCH (:TCM_TabooRule)-[:TCM_FORBIDS]->() RETURN count(*) AS c"
    )


def import_bundle(bundle: Bundle, settings: Settings) -> dict:
    """清空整库（节点/关系/约束/索引）后重建；同 bundle_version 直接返回当前计数。"""
    db = _Db(settings)
    try:
        snap = build(bundle)
        if db.bundle_version() == bundle.version:
            return {**db.counts(), "unresolved_forbidden": _unresolved_forbidden(db, snap)}

        # 顺序不能反：_clear 会删掉所有约束与索引，约束必须在清库之后建，
        # 否则下面的 MERGE 没有索引可走，会退化成按标签全表扫描。
        _clear(db)
        for query in CONSTRAINTS:
            db.run(query)

        for name, (label, key) in NODE_TABLES.items():
            query = (f"UNWIND $rows AS row MERGE (n:{label} {{{key}: row.{key}}}) "
                     "SET n += row")
            for rows in _batched(snap["nodes"][name]):
                db.run(query, rows=rows)

        for name, query in EDGE_QUERIES.items():
            for rows in _batched(snap["edges"][name]):
                db.run(query, rows=rows)

        # 版本最后写：中途失败不会留下“已导入”的假象。
        db.run(
            "MERGE (m:TCM_Meta {key: 'bundle_version'}) SET m.payload = $payload",
            payload=json.dumps({"version": bundle.version}, ensure_ascii=False),
        )

        return {**db.counts(), "unresolved_forbidden": _unresolved_forbidden(db, snap)}
    finally:
        db.close()


def main() -> None:
    settings = Settings()
    bundle = load_bundle(settings.bundle_dir)
    counts = import_bundle(bundle, settings)
    print(f"bundle={bundle.version} counts={counts}")


if __name__ == "__main__":
    main()
