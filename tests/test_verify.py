"""``etl.verify.mismatches``：节点数、关系数、样例查询三关都要过。

不连 Neo4j：把对账判据抽成纯函数，专门锁「半张图」这类事故。
"""

from __future__ import annotations

from dataclasses import dataclass

from etl.verify import mismatches


@dataclass
class FakeBundle:
    counts: dict
    version: str = "2026.11.29.4"


BUNDLE = FakeBundle({"atoms": 102, "syndromes": 23, "corpus_docs": 20989})

HEALTHY = {
    "atoms": 102, "syndromes": 23, "herbs": 706, "formulas": 20989, "relationships": 92450,
}
SAMPLE = {"syndrome": "脾胃虚寒证", "formula": "附子理中汤"}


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
