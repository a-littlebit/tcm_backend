"""古籍候选的 LLM 融合判定：只标方向，不选方、不改已映射结果。

判定粒度是「每首候选方 vs 患者原话 + 当前证型」。模型只回答 relevance
（相关度）与 direction（寒热虚实等方向），``invalid`` / ``opposite`` 仍然
留在结果里并带上标记，由上层决定是否降级展示；本模块不删任何候选。

失败语义：LLM 不可用时返回空列表（``status="skip"``），调用方必须保持
``AncientEvidence.mapped`` / ``merged`` 原样——古籍是佐证，不能因为一次
判定失败就丢掉已经检索到的方。
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Literal

from pydantic import BaseModel, Field

from ..retrieval.ancient import AncientHit
from .chat import LLMUnavailable, StructuredChat

MAX_CANDIDATES = 15

Relevance = Literal["strong_match", "match", "weak", "invalid"]
Direction = Literal["same", "opposite", "unknown"]


class Verdict(BaseModel):
    """一首候选方的判定结果。"""

    relevance: Relevance
    basis: str = ""
    direction: Direction = "unknown"


class FusionItem(Verdict):
    """模型输出的一项：必须带方名，便于与候选对齐。"""

    name: str


class FusionJudgement(BaseModel):
    """一次融合判定的结构化输出。"""

    verdicts: list[FusionItem] = Field(default_factory=list)


class FusionResult(list[tuple[AncientHit, Verdict]]):
    """``list`` 子类，额外携带 ``status``（``ok`` / ``skip``）。

    上层按列表处理即可；需要区分「判定失败」时读 ``status``。
    """

    status: str = "ok"


_SYSTEM = """你是中医脾胃病门诊的复核医师。系统已检索到一批古籍候选方，
并给出患者原话与当前证型。请逐首判定候选方与「患者原话 + 当前证型」的关系。

relevance 四档：
- strong_match：功效方向一致，且功效段里有能对应患者原话具体症状的表述；
- match：治法方向一致，但原话里的具体症状在功效段找不到明确对应；
- weak：可能相关，但证据不足或只有泛泛的脾胃功效；
- invalid：方向相反，或与该证型/原话明显无关，或不宜使用。

direction 三档：
- same：与当前证型的寒热虚实方向一致；
- opposite：方向相反（寒热相反、虚实相反、升降相反、补泻相反）；
- unknown：无法判断。

硬性要求：
1. name 必须从候选清单里逐字照抄，不得改写、简写或新增。
2. 每首候选都要给出判定；拿不准时用 weak + unknown，不要漏项。
3. basis 用不超过 40 字说明依据，优先引用该方功效段原文或证型治法词。
4. 只输出候选清单内的方，不要输出清单外的方。"""


def _prompt(query_text: str, syndrome_name: str, candidates: list[AncientHit]) -> str:
    lines = [
        f"患者原话：{query_text.strip()}",
        f"当前证型：{syndrome_name or '（未提供）'}",
        f"候选方（{len(candidates)} 首）：",
    ]
    for i, hit in enumerate(candidates, 1):
        extra = hit.function or hit.usage or ""
        lines.append(f"[{i}] {hit.name} | {extra}")
    return "\n".join(lines)


def _result(
    pairs: list[tuple[AncientHit, Verdict]], status: str
) -> FusionResult:
    out = FusionResult(pairs)
    out.status = status
    return out


def judge_query(quotes: Iterable[str]) -> str:
    """把原子原话拼成仲裁输入：去空白、去重、保序、单句分号分隔。

    仲裁输入从「整段对话」改成「当前有效证据的原始表述」，理由有二：
    原话没有寒暄与追问的上下文噪声，且不随轮次增长而稀释。
    """
    seen: set[str] = set()
    out: list[str] = []
    for quote in quotes:
        text = " ".join(str(quote or "").split())
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return "；".join(out)


def judge_formulas(
    quotes: Iterable[str],
    syndrome_name: str,
    candidates: list[AncientHit],
    chat: StructuredChat,
) -> list[tuple[AncientHit, Verdict]]:
    """:func:`judge` 的仲裁入口：查询文本由原子原话拼接而成。"""
    return judge(judge_query(quotes), syndrome_name, candidates, chat)


def judge(
    query_text: str,
    syndrome_name: str,
    candidates: list[AncientHit],
    chat: StructuredChat,
) -> list[tuple[AncientHit, Verdict]]:
    """对候选方逐首判定；候选数硬上限 15，失败返回空结果且不改动入参。"""
    candidates = list(candidates)[:MAX_CANDIDATES]
    if not (query_text or "").strip() or not candidates:
        return _result([], "skip")

    try:
        judgement = chat.invoke(
            FusionJudgement, _SYSTEM, _prompt(query_text, syndrome_name, candidates)
        )
    except (LLMUnavailable, OSError, TimeoutError):
        return _result([], "skip")

    if not isinstance(judgement, FusionJudgement):
        judgement = FusionJudgement.model_validate(judgement)

    by_name: dict[str, FusionItem] = {}
    for item in judgement.verdicts:
        name = item.name.strip()
        if name:
            by_name[name] = item

    pairs: list[tuple[AncientHit, Verdict]] = []
    for hit in candidates:
        item = by_name.get(hit.name.strip())
        if item is None:
            continue
        pairs.append((
            hit,
            Verdict(
                relevance=item.relevance,
                basis=item.basis.strip(),
                direction=item.direction,
            ),
        ))
    return _result(pairs, "ok")
