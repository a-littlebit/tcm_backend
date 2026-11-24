"""知识图谱子图取样：标签无关的变长路径，只取 ``TCM_`` 前缀节点。

Neo4j 4.2 不支持把路径长度做成参数，因此深度用 f-string 拼接；调用方已把
``depth`` 限制在 1–3 的整数范围内。

节点 id 只由业务属性拼（不用 driver 的 ``element_id``）：Neo4j 4.x/5.x 的命名
不同，且 vis.js 需要稳定 id 才能在重绘时复用。
"""

from __future__ import annotations

from typing import Any

SEED_QUERY = """
MATCH (n)
WHERE any(l IN labels(n) WHERE l STARTS WITH 'TCM_')
RETURN n ORDER BY rand() LIMIT 1
"""

SUBGRAPH_QUERY = """
MATCH (start)
WHERE start.syndrome_id IN $ids OR start.atom_id IN $ids
   OR start.formula_id IN $ids OR start.name IN $ids
MATCH p = (start)-[*0..{depth}]-(n)
WITH nodes(p) AS ns
UNWIND ns AS ns_node
WITH DISTINCT ns_node AS node LIMIT $limit
WITH collect(node) AS nodes
MATCH (a)-[r]-(b)
WHERE a IN nodes AND b IN nodes
RETURN nodes, collect(DISTINCT r) AS rels
"""


class SubgraphExplorer:
    def __init__(self, driver: Any) -> None:
        self._driver = driver

    def subgraph(
        self, seeds: list[str], depth: int = 2, limit: int = 80
    ) -> tuple[list[dict], list[dict]]:
        with self._driver.session() as db:
            seed_ids = list(seeds)
            if not seed_ids:
                record = db.run(SEED_QUERY).single()
                if record is None:
                    return [], []
                seed_ids = self._identifiers(record["n"])

            query = SUBGRAPH_QUERY.format(depth=int(depth))
            record = db.run(query, ids=seed_ids, limit=int(limit)).single()
            if record is None:
                return [], []

            nodes = [self._node(node) for node in record["nodes"]]
            edges = [self._edge(rel) for rel in record["rels"]]
        return _dedupe(nodes), _dedupe(edges)

    @staticmethod
    def _identifiers(node: Any) -> list[str]:
        values = []
        for key in ("syndrome_id", "atom_id", "formula_id", "name", "gf_id"):
            value = node.get(key) if hasattr(node, "get") else None
            if value:
                values.append(str(value))
        return values

    @staticmethod
    def _node_key(node: Any) -> str:
        labels = list(node.labels)
        ident = (
            node.get("syndrome_id") or node.get("atom_id")
            or node.get("formula_id") or node.get("source_id")
            or node.get("gf_id") or node.get("name") or node.get("key") or "?"
        )
        return f"{labels[0] if labels else 'TCM_Node'}-{ident}"

    @classmethod
    def _node(cls, node: Any) -> dict:
        labels = list(node.labels)
        name = (
            node.get("name") or node.get("title") or node.get("key")
            or node.get("syndrome_id") or node.get("atom_id")
            or node.get("formula_id") or node.get("source_id") or "节点"
        )
        return {
            "id": cls._node_key(node),
            "label": str(name),
            "group": labels[0] if labels else "TCM_Node",
            "labels": labels,
            "title": {k: node[k] for k in node.keys() if k != "aliases"},
        }

    @classmethod
    def _edge(cls, rel: Any) -> dict:
        start, end = cls._node_key(rel.start_node), cls._node_key(rel.end_node)
        return {
            "id": f"{rel.type}-{start}-{end}",
            "from": start,
            "to": end,
            "label": rel.type.replace("TCM_", ""),
        }


def _dedupe(rows: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for row in rows:
        seen.setdefault(row["id"], row)
    return list(seen.values())
