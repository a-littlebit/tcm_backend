"""结构化原子识别：只允许在短清单内做选择，输出再过名称白名单。

prompt 只放症状**名称**，不放定义：定义对选择帮助很小，却会让 token 翻倍。
模型返回的名称必须逐字落在短清单里；未知名称一律丢弃。未知比例超过 30%
说明模型没有按清单作答（或在自创症状），整次结果作废，由调用方回退规则路径。
"""

from __future__ import annotations

import math

from pydantic import BaseModel, Field

from ..text.types import SymptomHit
from .chat import LLMUnavailable, StructuredChat

UNKNOWN_RATIO_MAX = 0.30
DEFAULT_CONFIDENCE = 0.9

_SYSTEM = """你是中医脾胃病门诊的症状标注员。任务：从患者原话中找出症状，并映射到给定清单里的名称。

规则：
1. 只能选择清单里出现的名称，必须逐字照抄，不得改写、简写或自创。
2. 否定不标：患者说「不反酸」「没那么胀」时，不要标反酸、胀满。
3. 不推断：只标患者明确说出的感受，不要根据行为反推症状。
4. 比喻要还原：「吃完就鼓包」→胃脘痞满，「胸口火辣辣」→烧心，
   「嗓子像卡东西」→咽部异物感。
5. 修饰关系单独标：「一吃凉的就犯」→遇冷加重，「吃完饭更胀」→餐后加重；
   「吃点东西能压下去」「饿的时候更疼」是缓解关系，不要标成餐后加重。
6. 宁缺勿滥：同样的意思不要拆成两条；把握不大就不标。
7. confidence 填 0~1 的把握度，逐字对应的明确表述给 0.9 以上。"""


class AtomItem(BaseModel):
    """模型选中的一个原子。"""

    name: str
    confidence: float = Field(default=DEFAULT_CONFIDENCE)


class AtomSelection(BaseModel):
    """一次原子识别的结构化输出。"""

    atoms: list[AtomItem] = Field(default_factory=list)


def _prompt(text: str, names: list[str]) -> str:
    listing = "\n".join(f"- {name}" for name in names)
    return (
        f"症状清单（名称，逐字照抄）：\n{listing}\n\n"
        f"患者原话：{text}\n\n"
        f"只从上述清单中选择，不要输出清单外的名称。"
    )


def _confidence(value: float) -> float:
    if not math.isfinite(value):
        return DEFAULT_CONFIDENCE
    return min(1.0, max(0.0, value))


def select_atoms(
    text: str,
    shortlist_names: list[str],
    chat: StructuredChat,
) -> tuple[list[SymptomHit], str]:
    """返回 ``(hits, status)``；status 为 ``ok:N`` / ``reject:unknown_ratio`` / ``skip:*``。

    ``hits`` 里的 ``atom_id`` 暂时存白名单名称，由调用方（normalize）用仓储
    映射回 ``L1-Sxxx``。这样本函数不依赖仓储，保持可单测。
    """
    text = (text or "").strip()
    names = list(dict.fromkeys(n.strip() for n in shortlist_names if n.strip()))
    if not text or not names:
        return [], "skip:empty"

    try:
        selection = chat.invoke(AtomSelection, _SYSTEM, _prompt(text, names))
    except (LLMUnavailable, OSError, TimeoutError) as exc:
        return [], f"skip:{type(exc).__name__}"

    allowed = set(names)
    total = len(selection.atoms)
    if total == 0:
        return [], "ok:0"

    unknown = sum(
        1 for item in selection.atoms if item.name.strip() not in allowed
    )
    if unknown / total > UNKNOWN_RATIO_MAX:
        return [], "reject:unknown_ratio"

    # 同名多次出现取最大置信度；顺序按模型首次给出的顺序。
    best: dict[str, float] = {}
    order: list[str] = []
    for item in selection.atoms:
        name = item.name.strip()
        if name not in allowed:
            continue
        if name not in best:
            order.append(name)
            best[name] = _confidence(item.confidence)
        else:
            best[name] = max(best[name], _confidence(item.confidence))

    hits = [
        SymptomHit(
            atom_id=name,
            name=name,
            source="text",
            confidence=best[name],
            raw="",
            match="llm",
        )
        for name in order
    ]
    return hits, f"ok:{len(hits)}"
