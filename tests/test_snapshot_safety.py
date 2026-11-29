"""snapshot 必须把 safety 的规则、红线、原子组投影成节点与边。

断言值取自 ``bundle-2026.11.30.1`` 的真实数据：计划里的 148 条是按「27 条指向
库外名」估的，包内实际是 175 条（28 条指向 22 个库外名，其中一个经
``name_resolution`` 的别名仍能连上）。
"""
import json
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


def test_herb_pregnancy_and_processing(snap):
    by_name = {r["name"]: r for r in snap["nodes"]["herb"]}
    assert by_name["附子"]["pregnancy"] == "caution"
    assert by_name["大黄"]["pregnancy"] == "caution"
    assert by_name["巴豆"]["pregnancy"] == "forbidden"
    # 清单是 40 / 35 条，但 8 个禁药名与 2 个慎药名库内没有对应药材，且
    # 川乌/草乌、牡丹皮/附子/肉桂 在清单里各出现两次；落到节点上只剩 30 / 30。
    assert sum(1 for r in snap["nodes"]["herb"] if r.get("pregnancy") == "forbidden") == 30
    assert sum(1 for r in snap["nodes"]["herb"] if r.get("pregnancy") == "caution") == 30
    assert by_name["附子"]["processing"].startswith("须先煎")
    assert by_name["甘草"].get("processing") is None


def test_syndrome_carries_sources(snap):
    rows = snap["nodes"]["syndrome"]
    assert all("sources" in r for r in rows)
    docs = {d["doc"] for r in rows for d in json.loads(r["sources"])}
    assert "WFCMS-FD" in docs


def test_guide_formula_carries_type(snap):
    rows = snap["nodes"]["guide_formula"]
    assert all(r["type"] == "汤剂" for r in rows)
    assert all(isinstance(json.loads(r["modifications"]), list) for r in rows)
    assert any(json.loads(r["modifications"]) for r in rows)
    assert all({"safety_note", "src"} <= r.keys() for r in rows)
    assert all(r["src"] for r in rows)


def test_meta_is_empty(snap):
    """Meta 只留版本号（由 import_graph 写），snapshot 不再投影任何 payload。"""
    assert snap["nodes"]["meta"] == []


def test_atoms_and_formulas_carry_order(snap):
    """顺序要在节点上落成 ordinal：MATCH 不保证顺序，短清单/首选都依赖它。"""
    atoms = snap["nodes"]["atom"]
    assert sorted(r["ordinal"] for r in atoms) == list(range(len(atoms)))
    formulas = {r["name"]: r for r in snap["nodes"]["guide_formula"]}
    assert formulas["附子理中汤"]["ordinal"] < formulas["四君子汤"]["ordinal"]


def test_syndrome_carries_gate(snap):
    by_id = {r["syndrome_id"]: r for r in snap["nodes"]["syndrome"]}
    assert json.loads(by_id["S-09"]["gate"])["min_primary"] == 1
    assert by_id["S-01"]["gate"] is None
