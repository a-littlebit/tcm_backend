"""``recall_atoms``：按 agent 自己组织的关键词召回候选症状原子。

**分词由模型负责，工具只按分隔符切开**：``query`` 里用空格分隔多个关键词
（像搜索引擎那样），工具不切句子、不判否定、不做任何自然语言理解。

召回池用后端验证过的短清单（分句语义 + 整句语义 + 字面 + 修饰常驻的并集），
这里只负责**排序提示**，不负责裁剪召回范围：

- 短清单返回的是知识库顺序，不能按位置截断（截断等于随机丢原子），
  所以先给池子里每个名称算一个可解释的综合匹配分
  （名称命中 / 语义相似度 / BM25 字面分），再取前 ``top_k``；
- 多个关键词各自召回后取并集，同一原子的语义分与字面分取各词的最大值；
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
    query: str = Field(
        description=(
            "检索关键词，多个用空格分隔（如「胃脘胀满 嗳气 口苦」）。"
            "一句话里有多件事就分几次调用，每次只查一个主题；"
            "不要把整段病史贴进来。"
        )
    )
    top_k: int = Field(default=20, ge=1, le=50, description="返回候选数上限")


_NON_WORD = re.compile(r"[^\w\u4e00-\u9fff]+", re.UNICODE)
# 分隔符：空格为主，兼容模型写成逗号/顿号/分号的情况。
_SEP = re.compile(r"[\s，,、;；/]+")


def split_terms(query: str) -> list[str]:
    """按分隔符切关键词。这是纯切分，不做任何语义处理。"""
    return [term for term in _SEP.split(query or "") if term]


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

    ``query`` 可含多个空格分隔的关键词：逐词召回后取并集，同一原子的
    语义分、字面分、名称档都取各词的最大值。单词查询与旧行为完全一致。
    """
    terms = split_terms(query) or [query]
    atoms = repo.atoms()
    by_name = {record["name"]: atom_id for atom_id, record in atoms.items()}

    names: list[str] = []
    seen: set[str] = set()
    semantic: dict[str, float] = {}
    lexical: dict[str, float] = {}
    compacts: list[str] = []

    for term in terms:
        for name in build_shortlist(term, repo, embedder):
            if name not in seen:
                seen.add(name)
                names.append(name)
        for name, value in semantic_scores(term, repo, embedder).items():
            if value > semantic.get(name, -1.0):
                semantic[name] = value
        for name, value in lex_scores(term, repo).items():
            if value > lexical.get(name, -1.0):
                lexical[name] = value
        compacts.append(_compact(term))

    scored: list[tuple[float, int, str, str]] = []
    for position, name in enumerate(names):
        compact_name = _compact(name)
        tier = max((_name_tier(cq, compact_name) for cq in compacts), default=0)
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


def agent_facing(candidates: list[dict], repo) -> list[dict]:
    """给 Agent 的候选只留 name + definition。

    id 是内部键，score 在原型里被证明会干扰模型判断；definition 让 Agent
    能向用户解释候选取舍，减少凭空发挥。
    """
    by_id = repo.atoms()
    return [
        {
            "name": row["name"],
            "definition": str(by_id.get(row["atom_id"], {}).get("definition") or ""),
        }
        for row in candidates
    ]


def build(deps) -> ToolSpec:
    def handler(state: AgentState, args: RecallArgs) -> ToolOutcome:
        require_not_frozen(state)
        query = (args.query or "").strip()
        if not query:
            raise ToolError("empty_query", "召回需要至少一个关键词；多个关键词用空格分隔")

        ranked = rank_candidates(
            query, deps.repo, getattr(deps, "embedder", None), args.top_k
        )
        candidates = agent_facing(ranked, deps.repo)
        return success(
            state,
            f"{len(candidates)} 个候选",
            candidates=candidates,
            hint="name 需逐字照抄；definition 可用于向用户解释候选取舍",
        )

    return ToolSpec(
        name="recall_atoms",
        description=TOOL_DESCRIPTIONS["recall_atoms"],
        args_model=RecallArgs,
        handler=handler,
    )
