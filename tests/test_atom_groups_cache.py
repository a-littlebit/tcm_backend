"""atom_groups 必须缓存：连续访问不应重复查库。"""

from __future__ import annotations

import os
from pathlib import Path

import pytest


def test_neo4j_atom_groups_is_cached():
    from tcm_inference.config import Settings
    from tcm_inference.graph.neo4j_repo import Neo4jRepository

    if not os.getenv("TCM_NEO4J_PASSWORD"):
        pytest.skip("需要 Neo4j")

    repo = Neo4jRepository(Settings())
    try:
        calls = []
        original = repo._read

        def counted(query, **params):
            if "TCM_AtomGroup" in query:
                calls.append(query)
            return original(query, **params)

        repo._read = counted
        first = repo.atom_groups
        second = repo.atom_groups
        assert first is second, "atom_groups 必须是缓存属性，两次访问返回同一对象"
        assert len(calls) == 1, f"atom_groups 只应查库一次，实际 {len(calls)} 次"
    finally:
        repo.close()


def test_memory_atom_groups_is_cached():
    from tcm_inference.graph.memory import InMemoryRepository

    root = os.getenv("TCM_BUNDLE_DIR")
    if not root:
        pytest.skip("需要发布包")

    repo = InMemoryRepository(Path(root))
    assert repo.atom_groups is repo.atom_groups
