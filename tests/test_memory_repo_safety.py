"""内存仓安全数据接口：直接读发布包，不依赖 Neo4j。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from tcm_inference.graph.memory import InMemoryRepository


@pytest.fixture(scope="module")
def repo():
    root = os.getenv("TCM_BUNDLE_DIR")
    if not root:
        pytest.skip("需要发布包（TCM_BUNDLE_DIR）")
    return InMemoryRepository(Path(root))


def test_herb_records_alias(repo):
    assert repo.herb_records(["丹皮"])["丹皮"]["name"] == "牡丹皮"


def test_incompatible_pairs(repo):
    pairs = repo.incompatible_pairs(["甘草", "甘遂"])
    assert pairs and pairs[0]["kind"] == "十八反"
    assert repo.incompatible_pairs(["甘草", "当归"]) == []


def test_taboo_rules(repo):
    tb10 = next(r for r in repo.taboo_rules(["黄连"]) if r["rule_id"] == "TB-10")
    assert tb10["triggers"] == [{"kind": "atom", "id": "L1-S012"}]


def test_red_flags_and_groups(repo):
    assert len(repo.red_flags()) == 12
    assert "G_胃脘痞胀" in repo.atom_groups()


def test_pregnancy_and_processing(repo):
    rec = repo.herb_records(["附子"])["附子"]
    assert rec["pregnancy"] == "caution"
    assert rec["processing"]
