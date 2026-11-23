"""内存仓储：用真实发布包构造，校验计数、原子、词表与指南方。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

BUNDLE = Path(
    os.environ.get(
        "TCM_BUNDLE_DIR",
        "D:/workspace/src/tcm/dist/bundle-2026.11.23.1",
    )
)

pytestmark = pytest.mark.skipif(not BUNDLE.is_dir(), reason="需要真实发布包")


@pytest.fixture(scope="module")
def repo():
    from tcm_inference.graph.memory import InMemoryRepository

    return InMemoryRepository(BUNDLE)


def test_satisfies_protocol(repo):
    from tcm_inference.graph.repository import KnowledgeRepository

    assert isinstance(repo, KnowledgeRepository)


def test_counts(repo):
    assert repo.bundle_version() == "2026.11.23.1"
    assert len(repo.atoms()) == 102
    assert len(repo.syndromes()) == 23


def test_atom(repo):
    assert repo.atom("L1-S001")["name"] == "胃脘痞满"


def test_term_index_colloquial(repo):
    bucket = repo.term_index()["胃里堵得慌"]
    assert ("L1-S001", 0.95) in bucket


def test_formulas_for(repo):
    formulas = repo.formulas_for("S-01")
    assert formulas
    assert all(f["type"] == "汤剂" for f in formulas)


def test_syndrome_index(repo):
    assert repo.syndrome("S-01")["name"] == "寒热错杂证"
