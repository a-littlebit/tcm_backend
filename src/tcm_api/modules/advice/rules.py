"""调方建议规则：本次随症加减 + 跨次四象限判断。纯函数。

加减规则来自知识包 `formulas[i].modifications`（71 条，64 条带 when_atoms）。
一期 `FormulaItem.from_guideline` 丢掉了这份数据；这里从仓储原始 dict 现取，
**不给推理层模型加字段**——加减规则是读取期派生物，不是推理结论。
"""

from __future__ import annotations


def adjustments(
    formulas: list[dict], formula_name: str, active_atoms: set[str],
) -> tuple[list[dict], list[dict]]:
    """返回 (命中规则, 无原子规则)。有 when_atoms 但没命中的不返回。"""
    formula = next((f for f in formulas if f.get("name") == formula_name), None)
    if formula is None:
        return [], []

    hits: list[dict] = []
    skipped: list[dict] = []
    for item in formula.get("modifications") or []:
        when = str(item.get("when") or "")
        add = list(item.get("add") or [])
        atoms = [str(a) for a in item.get("when_atoms") or []]
        if not atoms:
            # 只有文字描述的 7 条：不猜、不做关键词匹配，列出来让医生判断
            skipped.append({"when": when, "add": add, "source": "no_atoms"})
            continue
        matched = [a for a in atoms if a in active_atoms]
        if matched:
            hits.append({
                "when": when, "add": add,
                "matched_atoms": matched, "source": "atom",
            })
    return hits, skipped


def verdict(scale_delta: int | None, syndrome_changed: bool) -> dict:
    """四象限。不做剂量建议——知识包无剂量数据。"""
    if scale_delta is None:
        kind = "reassess" if syndrome_changed else "continue"
        reason = (
            "无量表分数可比，但证型已改变，建议重新辨证"
            if syndrome_changed else "无量表分数可比，证型未变，暂续原方观察"
        )
    elif scale_delta > 0 and not syndrome_changed:
        kind, reason = "continue", "量表改善且证型未变，建议继服"
    elif scale_delta > 0:
        kind, reason = "adjust", "量表改善但证型改变，按新证调整"
    elif syndrome_changed:
        kind, reason = "reassess", "量表未改善且证型改变，建议重新辨证"
    else:
        kind, reason = "adjust", "量表未改善但证型未变，建议原方加减"
    return {
        "kind": kind,
        "reason": reason,
        "basis": {"scale_delta": scale_delta, "syndrome_changed": syndrome_changed},
    }
