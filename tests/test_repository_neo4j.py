"""Neo4j 仓储：需要本机图库与 ``TCM_NEO4J_PASSWORD``，缺失时整文件跳过。"""

from __future__ import annotations

import os

import pytest

pytestmark = pytest.mark.skipif(
    not os.environ.get("TCM_NEO4J_PASSWORD"), reason="需要 TCM_NEO4J_PASSWORD"
)


@pytest.fixture(scope="module")
def repo():
    from tcm_inference.config import Settings
    from tcm_inference.graph.neo4j_repo import Neo4jRepository

    repository = Neo4jRepository(Settings())
    yield repository
    repository.close()


def test_satisfies_protocol(repo):
    from tcm_inference.graph.repository import KnowledgeRepository

    assert isinstance(repo, KnowledgeRepository)


def test_bundle_version(repo):
    assert repo.bundle_version() == "2026.11.23.1"


def test_atoms_count(repo):
    assert len(repo.atoms()) == 102


def test_resolve_herb(repo):
    assert repo.resolve_herb("甘草") == "甘草"


def test_term_index(repo):
    assert ("L1-S001", 0.95) in repo.term_index()["胃里堵得慌"]
