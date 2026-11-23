"""对账：图中计数与发布包 manifest 比对，并跑一条样例查询。

    uv run python -m etl.verify

不一致时以非零退出码结束，供 ``bootstrap`` 判断初始化是否完成。
"""

from __future__ import annotations

from neo4j import GraphDatabase

from tcm_inference.bundle import Bundle, load_bundle
from tcm_inference.config import Settings

# manifest.counts 的键 -> 图中计数名
CHECKED = {"atoms": "atoms", "syndromes": "syndromes"}

COUNT_QUERIES = {
    "atoms": "MATCH (n:TCM_Atom) RETURN count(n) AS c",
    "syndromes": "MATCH (n:TCM_Syndrome) RETURN count(n) AS c",
    "herbs": "MATCH (n:TCM_Herb) RETURN count(n) AS c",
    "formulas": "MATCH (n:TCM_Formula) RETURN count(n) AS c",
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


def verify(bundle: Bundle, settings: Settings) -> dict:
    """返回 ``{"ok": bool, "expected": ..., "actual": ..., "sample": ...}``。"""
    driver = GraphDatabase.driver(
        settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password)
    )
    try:
        actual = {name: _read(driver, query)["c"] for name, query in COUNT_QUERIES.items()}
        meta_keys = sorted(
            r["key"] for r in _read_all(
                driver, "MATCH (m:TCM_Meta) RETURN m.key AS key ORDER BY key"
            )
        )
        rec = _read(driver, SAMPLE)
        sample = {"syndrome": rec["syndrome"], "formula": rec["formula"]} if rec else None
    finally:
        driver.close()

    expected = {key: bundle.counts.get(key) for key in CHECKED}
    mismatched = {
        key: {"manifest": expected[key], "graph": actual[graph_key]}
        for key, graph_key in CHECKED.items()
        if expected[key] != actual[graph_key]
    }

    return {
        "ok": not mismatched,
        "bundle_version": bundle.version,
        "expected": expected,
        "actual": actual,
        "mismatched": mismatched,
        "meta_keys": meta_keys,
        "sample": sample,
    }


def main() -> None:
    settings = Settings()
    bundle = load_bundle(settings.bundle_dir)
    result = verify(bundle, settings)

    print(f"bundle_version={result['bundle_version']}")
    for key, graph_key in CHECKED.items():
        print(f"{key}: manifest={result['expected'][key]} graph={result['actual'][graph_key]}")
    print(f"meta_keys={result['meta_keys']}")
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
