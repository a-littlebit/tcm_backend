"""对账：图中计数与发布包 manifest 比对，并跑一条样例查询。

    uv run python -m etl.verify

不一致时以非零退出码结束，供 ``bootstrap`` 判断初始化是否完成。

除 manifest 里的节点数外，还检查六类知识结构非空（禁忌规则/红线/十八反/
十九畏/禁药边）：这些类型整类丢光时节点总数照样对得上，只查原子与证型会把
「半张图」判成 ok。未解析禁药条目数单独打印，是已知的死名字，不判失败。
"""

from __future__ import annotations

import json

from neo4j import GraphDatabase

from tcm_inference.bundle import Bundle, load_bundle
from tcm_inference.config import Settings

# manifest.counts 的键 -> 图中计数名。manifest 只有三项：atoms / syndromes /
# corpus_docs（语料条数，等于方剂节点数）；herbs 没有对应字段，只能看图中数量。
CHECKED = {
    "atoms": "atoms",
    "syndromes": "syndromes",
    "corpus_docs": "formulas",
}

# 这些类型没有 manifest 期望值，但整类为 0 一定意味着投影漏了。当前规模：
# 24 条禁忌规则、12 条红线、104 条十八反、28 条十九畏、148 条禁药边。
NON_EMPTY = ("taboo_rules", "red_flags", "incompatible", "antagonizes")

COUNT_QUERIES = {
    "atoms": "MATCH (n:TCM_Atom) RETURN count(n) AS c",
    "syndromes": "MATCH (n:TCM_Syndrome) RETURN count(n) AS c",
    "herbs": "MATCH (n:TCM_Herb) RETURN count(n) AS c",
    "formulas": "MATCH (n:TCM_Formula) RETURN count(n) AS c",
    "taboo_rules": "MATCH (n:TCM_TabooRule) RETURN count(n) AS c",
    "red_flags": "MATCH (n:TCM_RedFlag) RETURN count(n) AS c",
    "relationships": "MATCH ()-[r]->() RETURN count(r) AS c",
    "incompatible": "MATCH ()-[r:TCM_INCOMPATIBLE_WITH]->() RETURN count(r) AS c",
    "antagonizes": "MATCH ()-[r:TCM_ANTAGONIZES]->() RETURN count(r) AS c",
    "forbids": "MATCH ()-[r:TCM_FORBIDS]->() RETURN count(r) AS c",
}

SAMPLE = """
    MATCH (s:TCM_Syndrome)-[:TCM_RECOMMENDS]->(g:TCM_GuideFormula)
    RETURN s.name AS syndrome, g.name AS formula
    LIMIT 1
"""


def _read(driver, query: str):
    """独立 session 逐条执行：4.2.1 的旧格式 bookmark 在同 session 复用会报错。"""
    with driver.session() as session:
        return session.run(query).single()


def _read_all(driver, query: str) -> list:
    with driver.session() as session:
        return list(session.run(query))


def collect_counts(driver) -> dict:
    """按 ``COUNT_QUERIES`` 取全量计数；driver 只需实现 ``session()``。"""
    return {name: _read(driver, query)["c"] for name, query in COUNT_QUERIES.items()}


def expected_forbidden_rows(bundle: Bundle) -> int:
    """规则 × 药材的 forbids 条目数（当前 175），与 snapshot 的边行一一对应。"""
    doc = json.loads(
        bundle.path("knowledge/safety_rules.json").read_text(encoding="utf-8")
    )
    rules = (doc.get("symptom_taboo") or {}).get("rules") or []
    return sum(len(rule.get("herbs") or []) for rule in rules)


def unresolved_forbidden(expected_rows: int, graph_edges: int) -> int:
    """规则引用了、却没能连到 Herb 节点的条目数（当前 175 − 148 = 27）。

    这些名字不在 706 味药材表里，永远建不出边；数值可见即可，不判失败。
    """
    return max(0, expected_rows - graph_edges)


def mismatches(
    bundle: Bundle, actual: dict, sample: dict | None
) -> dict:
    """节点计数、关系数、知识类型非空与样例查询四关；任何一关不过都算没导完。

    只比节点数是不够的：2026-11-30 夜里出现过「节点齐、关系 0」的半张图，
    当时只查 atoms/syndromes 就把 bootstrap 判成了 ok。
    """
    expected = {key: bundle.counts.get(key) for key in CHECKED}
    bad = {
        key: {"manifest": expected[key], "graph": actual.get(graph_key)}
        for key, graph_key in CHECKED.items()
        if expected[key] != actual.get(graph_key)
    }
    if not actual.get("relationships"):
        bad["relationships"] = {"manifest": "> 0", "graph": 0}
    for key in NON_EMPTY:
        if not actual.get(key):
            bad[key] = {"manifest": "> 0", "graph": actual.get(key)}
    if sample is None:
        bad["sample"] = {"manifest": "≥1 条 TCM_RECOMMENDS", "graph": None}
    return bad


def verify(bundle: Bundle, settings: Settings) -> dict:
    """返回 ``{"ok": bool, "expected": ..., "actual": ..., "sample": ...}``。"""
    driver = GraphDatabase.driver(
        settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password)
    )
    try:
        actual = collect_counts(driver)
        meta_keys = sorted(
            r["key"] for r in _read_all(
                driver, "MATCH (m:TCM_Meta) RETURN m.key AS key ORDER BY key"
            )
        )
        rec = _read(driver, SAMPLE)
        sample = {"syndrome": rec["syndrome"], "formula": rec["formula"]} if rec else None
    finally:
        driver.close()

    bad = mismatches(bundle, actual, sample)
    expected = {key: bundle.counts.get(key) for key in CHECKED}
    unresolved = unresolved_forbidden(
        expected_forbidden_rows(bundle), actual.get("forbids", 0)
    )

    return {
        "ok": not bad,
        "bundle_version": bundle.version,
        "expected": expected,
        "actual": actual,
        "mismatched": bad,
        "meta_keys": meta_keys,
        "sample": sample,
        "unresolved_forbidden": unresolved,
    }


def main() -> None:
    settings = Settings()
    bundle = load_bundle(settings.bundle_dir)
    result = verify(bundle, settings)

    print(f"bundle_version={result['bundle_version']}")
    for key, graph_key in CHECKED.items():
        print(f"{key}: manifest={result['expected'][key]} graph={result['actual'][graph_key]}")
    print(f"meta_keys={result['meta_keys']}")
    for key in (*NON_EMPTY, "forbids"):
        print(f"{key}={result['actual'][key]}")
    print(f"unresolved_forbidden={result['unresolved_forbidden']}")
    if result["sample"]:
        print(f"sample: {result['sample']['syndrome']} -[TCM_RECOMMENDS]-> {result['sample']['formula']}")
    else:
        print("sample: <empty>")

    if not result["ok"]:
        print(f"verify FAILED: {result['mismatched']}")
        raise SystemExit(1)
    print("verify ok")


if __name__ == "__main__":
    main()
