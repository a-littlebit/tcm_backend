"""``etl.import_graph._clear`` 的清库范围与收敛性。

不连 Neo4j：用一个记账假库验证「删节点 → 删约束 → 删索引」的顺序与语句形态。

**假库带步数熔断**：2026-11-29 夜里这里踩过一次——旧的 ``_clear`` 用
``MATCH (n) WHERE any(...)`` 开头，而假库只认另一个前缀，于是节点数永不减少，
``while`` 死循环、每轮往列表追加字符串，最后把机器内存吃光、把编辑器拖崩。
现在任何「删除语句不生效」的实现都会在 50 步内抛错，而不是继续吃内存。
"""

from __future__ import annotations

import pytest

from etl.import_graph import _clear

MAX_STEPS = 50


class FakeDb:
    def __init__(self, nodes: int = 12000, *, dec_per_delete: int = 10000) -> None:
        self.nodes = nodes
        self.dec_per_delete = dec_per_delete
        self.ran: list[str] = []

    def scalar(self, query: str, key: str = "c"):
        if len(self.ran) > MAX_STEPS:
            raise AssertionError(
                f"_clear 超过 {MAX_STEPS} 步仍未收敛：最后一条 {self.ran[-1]!r}"
            )
        return self.nodes

    def run(self, query: str, **params) -> None:
        self.ran.append(query)
        if "DETACH DELETE" in query:
            self.nodes = max(0, self.nodes - self.dec_per_delete)

    def names(self, query: str) -> list[str]:
        if "CONSTRAINT" in query.upper():
            return ["tcm_atom_id", "tcm_herb_name"]
        if "INDEX" in query.upper():
            return ["tcm_herb_aliases"]
        raise AssertionError(f"意外的查询：{query}")


def test_clear_deletes_every_node_in_batches() -> None:
    db = FakeDb(nodes=25000)

    _clear(db)

    deletes = [q for q in db.ran if "DETACH DELETE" in q]
    assert len(deletes) == 3          # 25000 → 15000 → 5000 → 0
    assert db.nodes == 0


def test_clear_drops_constraints_before_indexes() -> None:
    db = FakeDb(nodes=10)

    _clear(db)

    drops = [q for q in db.ran if q.startswith("DROP")]
    assert drops == [
        "DROP CONSTRAINT `tcm_atom_id` IF EXISTS",
        "DROP CONSTRAINT `tcm_herb_name` IF EXISTS",
        "DROP INDEX `tcm_herb_aliases` IF EXISTS",
    ]


def test_clear_targets_all_labels_not_just_tcm() -> None:
    """整库专用：不能只删 TCM_ 前缀，否则别的图谱会残留。"""
    db = FakeDb(nodes=10)

    _clear(db)

    delete = next(q for q in db.ran if "DETACH DELETE" in q)
    assert "STARTS WITH" not in delete
    assert "labels(n)" not in delete


def test_clear_fails_fast_when_delete_does_nothing() -> None:
    """回归锁：删除语句不生效时必须抛错，不能死循环吃内存。"""
    db = FakeDb(nodes=10, dec_per_delete=0)

    with pytest.raises(AssertionError, match="仍未收敛"):
        _clear(db)
