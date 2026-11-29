"""``etl.verify``：节点数、关系数、知识类型非空、样例查询四关都要过。

不连 Neo4j：把对账判据抽成纯函数，专门锁「半张图」这类事故；计数读取用假
driver 断言每条 ``COUNT_QUERIES`` 都被执行、返回值被正确采集。
"""

from __future__ import annotations

from dataclasses import dataclass

from etl.verify import (
    COUNT_QUERIES,
    NON_EMPTY,
    collect_counts,
    mismatches,
    unresolved_forbidden,
)


@dataclass
class FakeBundle:
    counts: dict
    version: str = "2026.11.30.1"


BUNDLE = FakeBundle({"atoms": 102, "syndromes": 23, "corpus_docs": 20989})

HEALTHY = {
    "atoms": 102, "syndromes": 23, "herbs": 706, "formulas": 20989,
    "taboo_rules": 24, "red_flags": 12, "relationships": 92450,
    "incompatible": 104, "antagonizes": 28, "forbids": 148,
}
SAMPLE = {"syndrome": "脾胃虚寒证", "formula": "附子理中汤"}


@dataclass
class _Result:
    row: dict | None

    def single(self):
        return self.row

    def __iter__(self):
        return iter([] if self.row is None else [self.row])


class FakeDriver:
    """只认 ``COUNT_QUERIES`` 里的语句，返回预先给好的计数。"""

    def __init__(self, actual: dict):
        self.actual = actual
        self.seen: list[str] = []

    def session(self):
        driver = self

        class _Session:
            def __enter__(self):
                return self

            def __exit__(self, *exc) -> bool:
                return False

            def run(self, query: str, **_params):
                driver.seen.append(query)
                for name, sql in COUNT_QUERIES.items():
                    if sql == query:
                        return _Result({"c": driver.actual.get(name)})
                raise AssertionError(f"未预期的查询: {query}")

        return _Session()


def test_healthy_graph_has_no_mismatch() -> None:
    assert mismatches(BUNDLE, HEALTHY, SAMPLE) == {}


def test_zero_relationships_is_a_failure() -> None:
    """回归锁：节点齐但关系为 0 的半张图，必须判失败（2026-11-30 事故）。"""
    half = dict(HEALTHY, relationships=0)

    bad = mismatches(BUNDLE, half, None)

    assert "relationships" in bad
    assert "sample" in bad


def test_missing_sample_alone_is_a_failure() -> None:
    assert "sample" in mismatches(BUNDLE, HEALTHY, None)


def test_each_manifest_count_is_checked() -> None:
    for manifest_key, graph_key in (("atoms", "atoms"), ("syndromes", "syndromes"),
                                    ("corpus_docs", "formulas")):
        bad = mismatches(BUNDLE, dict(HEALTHY, **{graph_key: 0}), SAMPLE)
        assert manifest_key in bad, manifest_key


def test_herbs_has_no_manifest_counter_and_is_not_compared() -> None:
    """manifest 里没有 herbs 字段，不能凭空造一个期望值把自己判失败。"""
    assert "herbs" not in mismatches(BUNDLE, dict(HEALTHY, herbs=0), SAMPLE)


def test_each_knowledge_type_must_be_non_empty() -> None:
    """整类规则/边丢光时节点数照样对，必须单独卡「> 0」。"""
    for key in NON_EMPTY:
        bad = mismatches(BUNDLE, dict(HEALTHY, **{key: 0}), SAMPLE)
        assert key in bad, key


def test_collect_counts_reads_every_query() -> None:
    driver = FakeDriver(HEALTHY)

    got = collect_counts(driver)

    assert got == {key: HEALTHY[key] for key in COUNT_QUERIES}
    assert len(driver.seen) == len(COUNT_QUERIES)
    for name in ("taboo_rules", "red_flags", "incompatible", "antagonizes", "forbids"):
        assert name in COUNT_QUERIES


def test_unresolved_forbidden_is_the_gap() -> None:
    """175 条规则×药材条目，图上只连出 148 条边 → 27 条库外名字。"""
    assert unresolved_forbidden(175, 148) == 27
    assert unresolved_forbidden(175, 175) == 0
    assert unresolved_forbidden(175, 180) == 0
