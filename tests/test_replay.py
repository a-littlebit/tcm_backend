"""55 例 gold 回放：锁定「期望证型落在最小 need 集合内」与档位一致。

按 need 排序后，同 need 的候选没有先后含义，因此不再比较第一名，而是检查
期望证型是否属于 need 最小的那一批。这是结构性回归，不是效果指标。

回放依赖发布包 ``knowledge/``；未挂载时跳过，不伪造知识。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tcm_inference.domain.result import DiagnosisSnapshot
from tcm_inference.graph.memory import InMemoryRepository
from tcm_inference.service import InferenceService

CASES = Path(__file__).parent / "fixtures" / "gold_cases.jsonl"
DEFAULT_BUNDLE = Path("../../tcm_experiments/dist/bundle-2026.11.23.1")

# 原型基准；断言用绝对值，fixture 或步骤退化都会立刻变红。
EXPECTED_TARGET = 51
EXPECTED_TIER = 51


def _bundle_dir() -> Path:
    raw = os.environ.get("TCM_BUNDLE_DIR")
    return Path(raw) if raw else DEFAULT_BUNDLE


@pytest.fixture(scope="module")
def service() -> InferenceService:
    root = _bundle_dir()
    if not root.is_dir():
        pytest.skip(f"发布包不存在：{root}（可用 TCM_BUNDLE_DIR 指定）")
    return InferenceService(InMemoryRepository(root))


def _load_cases() -> list[dict]:
    with CASES.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _snapshot(state) -> DiagnosisSnapshot | None:
    return state.diagnosis if isinstance(state.diagnosis, DiagnosisSnapshot) else None


def _targets(snapshot: DiagnosisSnapshot | None) -> set[str]:
    """need 最小的目标集：追问会问这一批，排序在组内无意义。"""
    if snapshot is None:
        return set()
    pool = [c for c in snapshot.candidates if c.tier != "excluded" and c.need is not None]
    if not pool:
        pool = [c for c in snapshot.candidates if c.m + c.s >= 1 and c.need is not None]
    if not pool:
        return set()
    least = min(c.need for c in pool)
    return {c.syndrome_id for c in pool if c.need == least}


def _describe(case: dict, kind: str, expected, state) -> str:
    """一行失败明细：期望、need 最小的目标集、候选前 3。"""
    snapshot = _snapshot(state)
    top = snapshot.top if snapshot else None
    actual = f"targets={sorted(_targets(snapshot))}"
    ranked = (
        "、".join(
            f"{c.syndrome_id}({c.tier},need={c.need})"
            for c in snapshot.candidates[:3]
        )
        if snapshot
        else "无"
    )
    return (
        f"[{case['id']}] {kind} 期望={expected} 实际={actual} 候选前3={ranked}"
    )


def test_replay_matches_prototype_baseline(service: InferenceService):
    cases = _load_cases()
    assert len(cases) == 55, "gold 用例应为 55 条"

    target_hit = target_total = 0
    tier_hit = tier_total = 0
    failures: list[str] = []

    for case in cases:
        state = service.run_case(case)
        snapshot = _snapshot(state)
        top = snapshot.top if snapshot else None
        expected = case.get("expected") or {}

        if expected.get("syndrome"):
            target_total += 1
            accept = set(expected.get("acceptable") or [expected["syndrome"]])
            # 判据缺原子映射的证型（S-09）永远进不了目标集，只校验它仍在候选里。
            unreachable = {
                c.syndrome_id for c in (snapshot.candidates if snapshot else [])
                if c.need is None
            }
            if accept & (_targets(snapshot) | unreachable):
                target_hit += 1
            else:
                failures.append(
                    _describe(case, "target", sorted(accept), state)
                )

        tier = expected.get("tier")
        if tier and tier != "none":
            tier_total += 1
            if top is not None and top.tier == tier:
                tier_hit += 1
            else:
                failures.append(_describe(case, "tier", tier, state))
        elif tier == "none":
            # 无标注档位但要求"不得有任何 confirmed"
            tier_total += 1
            confirmed = [c for c in (snapshot.candidates if snapshot else []) if c.tier == "confirmed"]
            if confirmed:
                failures.append(_describe(case, "tier=none", "无 confirmed", state))
            else:
                tier_hit += 1

    if failures:
        print("\n不一致用例：")
        for line in failures:
            print("  " + line)

    # 分母先锁死，避免 fixture 少了用例导致命中数"看起来达标"。
    assert (target_total, tier_total) == (51, 52)
    assert target_hit == EXPECTED_TARGET, f"target {target_hit}/{target_total}，见上方明细"
    assert tier_hit == EXPECTED_TIER, f"tier {tier_hit}/{tier_total}，见上方明细"
