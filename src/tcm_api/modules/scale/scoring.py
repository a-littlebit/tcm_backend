"""44 题计分。纯函数，不碰 I/O。

- 单题 0–3，**越小越好**。
- 领域分 = (3 - 该领域平均原始分)/3*100，裁到 0–100。
- 总分 = (生理+独立)/2 ×0.5 + 心理 ×0.3 + (环境+自评)/2 ×0.2，四舍五入。
- **未作答的题不参与平均**，不按 0 分计入——漏答一题不该被算成"那题最差"。
"""

from __future__ import annotations

from . import definition


def _average(answers: dict[str, int], start: int, end: int) -> float | None:
    values = [answers[str(q)] for q in range(start, end + 1) if str(q) in answers]
    return sum(values) / len(values) if values else None


def _to_century(avg: float | None) -> float:
    if avg is None:
        return 0.0
    return max(0.0, min(100.0, (3 - avg) / 3 * 100))


def validate(answers: dict[str, int]) -> list[int]:
    """校验作答；返回缺题号（升序）。非法值直接抛 ValueError。"""
    for key, value in answers.items():
        try:
            qid = int(key)
        except (TypeError, ValueError):
            raise ValueError(f"题号必须是数字：{key!r}") from None
        if qid not in definition.QUESTION_SET:
            raise ValueError(f"题号 {qid} 不在 1–44 内")
        if not isinstance(value, int) or isinstance(value, bool):
            raise ValueError(f"题号 {qid} 的答案必须是整数")
        if not 0 <= value <= 3:
            raise ValueError(f"题号 {qid} 的答案越界：{value}（允许 0–3）")
    return [q for q in definition.QUESTION_IDS if str(q) not in answers]


def score(answers: dict[str, int]) -> dict:
    """返回 `{total, domains, factors}`。"""
    domains = {
        key: round(_to_century(_average(answers, s, e)), 1)
        for key, (s, e) in definition.DOMAIN_RANGES.items()
    }
    factors = {
        key: round(_to_century(_average(answers, s, e)), 1)
        for key, (s, e) in definition.FACTOR_RANGES.items()
    }
    physiological = (domains["physiological"] + domains["independence"]) / 2
    social = (domains["environmental"] + domains["subjective"]) / 2
    weights = definition.WEIGHTS
    total = round(
        physiological * weights["physiological"]
        + domains["psychological"] * weights["psychological"]
        + social * weights["social"]
    )
    return {"total": int(total), "domains": domains, "factors": factors}
