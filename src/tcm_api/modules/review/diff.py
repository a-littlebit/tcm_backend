"""舌象原子增删：唯一实现在后端。

前端**不实现**这份 diff。前后端各写一份看着"好测"，但那是两份真相：
只要空集口径差一点，时间轴显示的与接口返回的就会对不上。
"""

from __future__ import annotations


def tongue_diff(previous: list[str] | None, current: list[str]) -> dict:
    """相邻两次就诊的集合差。首次就诊 previous=None，removed 恒空。"""
    now = set(current)
    if previous is None:
        return {"added": sorted(now), "removed": []}
    before = set(previous)
    return {"added": sorted(now - before), "removed": sorted(before - now)}
