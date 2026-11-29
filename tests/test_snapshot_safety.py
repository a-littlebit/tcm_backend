"""snapshot 必须把 safety 的规则、红线、原子组投影成节点与边。

断言值取自 ``bundle-2026.11.30.1`` 的真实数据：计划里的 148 条是按「27 条指向
库外名」估的，包内实际是 175 条（28 条指向 22 个库外名，其中一个经
``name_resolution`` 的别名仍能连上）。
"""
from pathlib import Path

import pytest

from etl.snapshot import build
from tcm_inference.bundle import load_bundle


@pytest.fixture(scope="module")
def snap():
    import os
    root = os.getenv("TCM_BUNDLE_DIR")
    if not root:
        pytest.skip("需要发布包（TCM_BUNDLE_DIR）")
    return build(load_bundle(Path(root)))


def test_taboo_rules_are_projected(snap):
    rows = snap["nodes"]["taboo_rule"]
    assert len(rows) == 24
    by_id = {r["rule_id"]: r for r in rows}
    assert by_id["TB-11"]["superseded_by"] == "pregnancy"
    assert by_id["TB-04"]["trigger_type"] == "symptom"
    assert by_id["TB-01"]["normalized"] == ["外感", "风寒", "发热"]


def test_forbidden_herbs_become_edges(snap):
    assert len(snap["edges"]["forbids"]) == 175   # 28 条指向库外名，别名可救回 1 条


def test_triggers_become_edges(snap):
    rows = snap["edges"]["triggered_atom"]
    assert len(rows) == 5
    assert all(r["atom_id"].startswith("L1-S") for r in rows)
    assert len(snap["edges"]["triggered_syndrome"]) == 3


def test_red_flags_and_groups_are_projected(snap):
    assert len(snap["nodes"]["red_flag"]) == 12
    assert len(snap["nodes"]["atom_group"]) >= 2
    assert snap["edges"]["groups"], "原子组必须有连边"
