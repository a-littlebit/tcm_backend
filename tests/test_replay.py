"""55 例 gold 回放：锁定与原型一致的 top1 / tier 基准。

基准来自原型 ``eval/run_eval.py`` 的完整链路（无 LLM、无古籍）：
证型 Top-1 51/51，档位一致 51/52（C50 原型判 suspected，gold 标 confirmed）。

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
EXPECTED_TOP1 = 51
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


def _describe(case: dict, kind: str, expected, state) -> str:
    """一行失败明细：期望、实际 top、候选前 3。"""
    snapshot = _snapshot(state)
    top = snapshot.top if snapshot else None
    actual = f"{top.syndrome_id}({top.tier},{top.score:.2f})" if top else "无"
    ranked = (
        "、".join(f"{c.syndrome_id}({c.tier},{c.score:.2f})" for c in snapshot.candidates[:3])
        if snapshot
        else "无"
    )
    return (
        f"[{case['id']}] {kind} 期望={expected} 实际={actual} 候选前3={ranked}"
    )


def test_replay_matches_prototype_baseline(service: InferenceService):
    cases = _load_cases()
    assert len(cases) == 55, "gold 用例应为 55 条"

    top1_hit = top1_total = 0
    tier_hit = tier_total = 0
    failures: list[str] = []

    for case in cases:
        state = service.run_case(case)
        snapshot = _snapshot(state)
        top = snapshot.top if snapshot else None
        expected = case.get("expected") or {}

        if expected.get("syndrome"):
            top1_total += 1
            accept = set(expected.get("acceptable") or [expected["syndrome"]])
            if top is not None and top.syndrome_id in accept:
                top1_hit += 1
            else:
                failures.append(
                    _describe(case, "top1", sorted(accept), state)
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
    assert (top1_total, tier_total) == (51, 52)
    assert top1_hit == EXPECTED_TOP1, f"top1 {top1_hit}/{top1_total}，见上方明细"
    assert tier_hit == EXPECTED_TIER, f"tier {tier_hit}/{tier_total}，见上方明细"
