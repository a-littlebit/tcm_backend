"""图仓安全数据接口：需要本机图库与 ``TCM_NEO4J_PASSWORD``，缺失时整文件跳过。"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.getenv("TCM_NEO4J_PASSWORD"), reason="需要 Neo4j"
)


@pytest.fixture(scope="module")
def repo():
    from tcm_inference.config import Settings
    from tcm_inference.graph.neo4j_repo import Neo4jRepository

    r = Neo4jRepository(Settings())
    yield r
    r.close()


def test_herb_records_resolves_alias(repo):
    recs = repo.herb_records(["丹皮", "麻黄", "不存在的药"])
    assert recs["丹皮"]["name"] == "牡丹皮"
    assert recs["麻黄"]["is_toxic"] in (True, False)
    assert "不存在的药" not in recs


def test_herb_records_carry_pregnancy_and_processing(repo):
    recs = repo.herb_records(["附子"])
    assert recs["附子"]["pregnancy"] == "caution"
    assert recs["附子"]["processing"]


def test_incompatible_pairs_only_within_formula(repo):
    pairs = repo.incompatible_pairs(["甘草", "甘遂", "当归"])
    assert [(p["a"], p["b"]) for p in pairs] == [("甘草", "甘遂")]
    assert pairs[0]["kind"] == "十八反"
    assert repo.incompatible_pairs(["甘草", "当归"]) == []


def test_taboo_rules_filtered_by_formula(repo):
    rules = repo.taboo_rules(["黄连"])
    ids = {r["rule_id"] for r in rules}
    assert "TB-10" in ids
    tb10 = next(r for r in rules if r["rule_id"] == "TB-10")
    assert tb10["trigger_type"] == "symptom"
    assert {"kind": "atom", "id": "L1-S012"} in tb10["triggers"]
    assert "黄连" in tb10["forbidden"]


def test_red_flags_and_groups(repo):
    assert len(repo.red_flags()) == 12
    groups = repo.atom_groups()
    assert "G_胃脘痞胀" in groups
    assert set(groups["G_胃脘痞胀"]) == {"L1-S001", "L1-S002"}
