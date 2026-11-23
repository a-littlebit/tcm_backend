"""``recall_atoms``：按患者原话召回候选症状原子。

召回池用后端验证过的短清单（分句语义 + 整句语义 + 字面 + 修饰常驻的并集），
这里只负责**排序提示**，不负责裁剪召回范围：

- 短清单返回的是知识库顺序，不能按位置截断（截断等于随机丢原子），
  所以先给池子里每个名称算一个可解释的字面重合分，再取前 ``top_k``；
- 返回的候选是提示，不是白名单：Agent 可以引用前几轮已出现过的合法原子。
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from tcm_inference.text.shortlist import build as build_shortlist

from ..prompts import TOOL_DESCRIPTIONS
from ..state import AgentState
from .base import ToolError, ToolOutcome, ToolSpec, require_not_frozen, success


class RecallArgs(BaseModel):
    query: str = Field(description="患者原话或关键词")
    top_k: int = Field(default=20, ge=1, le=50, description="返回候选数上限")


def _segments(text: str) -> list[str]:
    seps = "，,。；;、！？!?\n\t 　（）()【】[]“”\"'：:"
    out, buf = [], []
    for ch in text or "":
        if ch in seps:
            if buf:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return out


def _bigrams(text: str) -> set[str]:
    """段内字符 2-gram：中文短句里比任何分词都稳，且不需要词典。"""
    grams: set[str] = set()
    for seg in _segments(text):
        grams |= {seg[i:i + 2] for i in range(len(seg) - 1)}
    return grams


def _dice(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    return 2 * len(a & b) / (len(a) + len(b))


def rank_candidates(query: str, repo, embedder, top_k: int) -> list[dict]:
    """返回 ``[{atom_id, name, score}]``，按字面重合度降序、KB 顺序破平。"""
    names = build_shortlist(query, repo, embedder)
    atoms = repo.atoms()
    by_name = {rec["name"]: aid for aid, rec in atoms.items()}
    query_grams = _bigrams(query)

    scored: list[tuple[float, int, str]] = []
    for pos, name in enumerate(names):
        rec = atoms[by_name[name]]
        haystack = " ".join([
            rec["name"],
            rec.get("definition") or "",
            *list(rec.get("colloquial") or []),
        ])
        scored.append((_dice(query_grams, _bigrams(haystack)), pos, name))

    scored.sort(key=lambda row: (-row[0], row[1]))
    return [
        {"atom_id": by_name[name], "name": name, "score": round(score, 4)}
        for score, _pos, name in scored[:top_k]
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
