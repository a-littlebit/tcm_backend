"""双实现一致性：同一输入下内存仓与图仓必须给出逐字段相同的结论。

这是图化改造唯一的正确性防护网：投影漏字段（如 ``type`` / ``sources`` /
``note``）、别名解析口径不同、或某一边悄悄多了/少了边，都会在这里变成逐字段
diff，而不是等线上出现「同一张方，两个入口两种结论」。

用例集见 ``fixtures/parity_cases.json``：覆盖无冲突、十八反、十九畏、妊娠
禁用/慎用、大毒/有毒/小毒、症状禁忌、证型禁忌、profile 禁忌。每条还带
``expect_action`` 与 ``expect_reasons``——两仓一起坏掉（比如同时漏了妊娠清单）
在这里同样会红，纯 parity 断言做不到这一点。

需要 Neo4j 与发布包：
    $env:TCM_NEO4J_PASSWORD = ...
    $env:TCM_BUNDLE_DIR = '.../bundle-2026.11.30.1'
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tcm_inference.config import Settings
from tcm_inference.domain.profile import PatientProfile
from tcm_inference.graph.memory import InMemoryRepository
from tcm_inference.graph.neo4j_repo import Neo4jRepository
from tcm_inference.safety import check_formula
from tcm_inference.service import InferenceService

CASES = json.loads(
    (Path(__file__).parent / "fixtures" / "parity_cases.json").read_text(encoding="utf-8")
)

# 4 个点选原子：胃脘隐痛 / 喜温喜按 / 便溏 / 纳呆，足以支撑「脾胃虚寒」confirmed。
CLICKED_ATOMS = ("L1-S004", "L1-S005", "L1-S014", "L1-S008")

pytestmark = pytest.mark.skipif(
    not (os.getenv("TCM_NEO4J_PASSWORD") and os.getenv("TCM_BUNDLE_DIR")),
    reason="需要 Neo4j 与发布包",
)


@pytest.fixture(scope="module")
def repos():
    mem = InMemoryRepository(Path(os.environ["TCM_BUNDLE_DIR"]))
    neo = Neo4jRepository(Settings())
    # 拿旧图比新包，diff 会指向错误的地方；版本不一致直接判为环境问题。
    assert mem.bundle_version() == neo.bundle_version(), (
        f"发布包 {mem.bundle_version()} 与图 {neo.bundle_version()} 版本不一致，请先 bootstrap"
    )
    yield mem, neo
    neo.close()


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_safety_report_matches(repos, case):
    mem, neo = repos
    kwargs = {
        "profile": PatientProfile(**(case.get("profile") or {})),
        "active_atoms": set(case.get("active_atoms") or []),
        "syndrome_id": case.get("syndrome_id") or "",
    }
    formula = {"name": case["name"], "composition": case["composition"]}

    got_mem = check_formula(formula, mem, **kwargs)
    got_neo = check_formula(formula, neo, **kwargs)

    # 逐字段相等：顺序也必须一致（safety 内部已按 kind/rule_id 定序）
    assert got_mem.action == got_neo.action
    assert got_mem.blocks == got_neo.blocks
    assert got_mem.reasons == got_neo.reasons
    assert getattr(got_mem, "warnings", None) == getattr(got_neo, "warnings", None)

    # 语义锚点：防止两仓一起退化（例如投影与内存索引同时漏掉某条规则）
    assert got_mem.action == case["expect_action"], got_mem.reasons
    joined = "\n".join(got_mem.reasons)
    for token in case.get("expect_reasons") or []:
        assert token in joined, f"{case['id']}: {token!r} 未出现在 {got_mem.reasons}"


def _diagnose(repo) -> object:
    service = InferenceService(repo)
    state = service.new_session("parity")
    state = service.submit_clicked(state, list(CLICKED_ATOMS))
    return service.run_diagnose(state).diagnosis


def test_diagnosis_snapshot_matches(repos):
    mem, neo = repos
    got_mem = _diagnose(mem)
    got_neo = _diagnose(neo)

    assert got_mem.top is not None and got_neo.top is not None
    assert got_mem.top.name == got_neo.top.name
    assert got_mem.top.tier == got_neo.top.tier
    assert got_mem.top.score == got_neo.top.score
    assert got_mem.top.evidence == got_neo.top.evidence

    # 全量候选再锁一层：档位、得分或排序漂移同样是回归
    assert [c.model_dump() for c in got_mem.candidates] == [
        c.model_dump() for c in got_neo.candidates
    ]
    assert got_mem.composite == got_neo.composite
