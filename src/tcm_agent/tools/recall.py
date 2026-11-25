"""``recall_atoms``：按患者原话召回候选症状原子。

召回池用后端验证过的短清单（分句语义 + 整句语义 + 字面 + 修饰常驻的并集），
这里只负责**排序提示**，不负责裁剪召回范围：

- 短清单返回的是知识库顺序，不能按位置截断（截断等于随机丢原子），
  所以先给池子里每个名称算一个可解释的综合匹配分
  （名称命中 / 语义相似度 / BM25 字面分），再取前 ``top_k``；
- 返回的候选是提示，不是白名单：Agent 可以引用前几轮已出现过的合法原子。
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from tcm_inference.text.shortlist import (
    build as build_shortlist,
    lex_scores,
    semantic_scores,
)

from ..prompts import TOOL_DESCRIPTIONS
from ..state import AgentState
from .base import ToolError, ToolOutcome, ToolSpec, require_not_frozen, success


class RecallArgs(BaseModel):
    query: str = Field(description="患者原话或关键词")
    top_k: int = Field(default=20, ge=1, le=50, description="返回候选数上限")


_NON_WORD = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)


def _compact(text: str) -> str:
    """去标点与空白，用于名称包含/顺序子序列判断。"""
    return _NON_WORD.sub("", text or "").lower()


def _ordered_subsequence(needle: str, haystack: str) -> bool:
    """needle 的每个字按顺序出现在 haystack 里即算命中（心…烦 → 心烦）。"""
    if len(needle) < 2:
        return False
    iterator = iter(haystack)
    return all(char in iterator for char in needle)


def _name_tier(query: str, name: str) -> int:
    if not query or not name:
        return 0
    if name in query or query in name:
        return 2
    return 1 if _ordered_subsequence(name, query) else 0


def rank_candidates(query: str, repo, embedder, top_k: int) -> list[dict]:
    """返回按综合匹配度降序的 ``[{atom_id, name, score}]``。

    分数 = 0.4*名称档 + 0.2*语义 + 0.15*BM25，天然分成互不重叠的四档：
    原样命中 ≥0.8、顺序命中 0.4–0.75、名称未命中 ≤0.35
    （仅语义 ≤0.2、仅字面 ≤0.15）。
    召回池仍由 build_shortlist 决定（含修饰原子常驻），这里只负责排序。
    """
    names = build_shortlist(query, repo, embedder)
    atoms = repo.atoms()
    by_name = {record["name"]: atom_id for atom_id, record in atoms.items()}
    semantic = semantic_scores(query, repo, embedder)
    lexical = lex_scores(query, repo)
    compact_query = _compact(query)

    scored: list[tuple[float, int, str, str]] = []
    for position, name in enumerate(names):
        tier = _name_tier(compact_query, _compact(name))
        value = min(
            1.0,
            0.4 * tier
            + 0.2 * max(0.0, semantic.get(name, 0.0))
            + 0.15 * lexical.get(name, 0.0),
        )
        scored.append((round(value, 4), position, by_name[name], name))

    scored.sort(key=lambda row: (-row[0], row[1]))
    return [
        {"atom_id": atom_id, "name": name, "score": score}
        for score, _position, atom_id, name in scored[:top_k]
    ]


def build(deps) -> ToolSpec:
    def handler(state: AgentState, args: RecallArgs) -> ToolOutcome:
        require_not_frozen(state)
        query = (args.query or "").strip()
        if not query:
            raise ToolError("empty_query", "召回需要一句患者原话或关键词")

        candidates = rank_candidates(
            query, deps.repo, getattr(deps, "embedder", None), args.top_k
        )
        return success(
            state,
            f"{len(candidates)} 个候选",
            candidates=candidates,
            hint="name 需逐字照抄；前几轮出现过的合法原子也可以直接用 atom_id 录入",
        )

    return ToolSpec(
        name="recall_atoms",
        description=TOOL_DESCRIPTIONS["recall_atoms"],
        args_model=RecallArgs,
        handler=handler,
    )
