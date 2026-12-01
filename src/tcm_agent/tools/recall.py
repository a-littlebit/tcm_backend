"""``recall_atoms``：按 agent 自己组织的关键词召回候选症状原子。

**分词由模型负责，工具只按分隔符切开**：``query`` 里用空格分隔多个关键词
（像搜索引擎那样），工具不切句子、不判否定、不做任何自然语言理解。

召回方式：每个关键词各算一路语义、一路字面，**只对名次做倒数求和**（RRF），
再按名称档分层、层内按票数排。

为什么用 RRF 而不是加权求和：语义是余弦 0–1、BM25 是经验压缩后的量，
两者量纲不同，``0.2*语义 + 0.15*BM25`` 的系数没有物理意义；多关键词之间
也各自分数不可比（某个词字面顺就能到 0.2+，靠语义命中的近义词只有 0.1）。
倒数排名只看名次，任何单调变换都不影响结果，两类尺度问题一起消失。

名称档（``_name_tier``）**不参与融合分**，只做排序的第一关键字：精确命中先露头，
层内再按 RRF 票数排。这样既保住「同名优先」，又不会让一个触发精度有限的信号
污染融合分。
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field

from tcm_inference.text.shortlist import lex_scores, semantic_scores

from ..prompts import TOOL_DESCRIPTIONS
from ..state import AgentState
from .base import ToolError, ToolOutcome, ToolSpec, require_not_frozen, success


# RRF 权重：语义 : 字面 = 2 : 1。名次按 1/rank 衰减（k=0）。
# 七十几条原子的库要用 k=0——文献默认的 k=60 会把名次压平，等于均匀投票
# （实测 @10 从 0.9200 掉到 0.6682）。
_W_SEM = 2.0
_W_LEX = 1.0
# 候选默认 15：窗口过大会让模型难选。实测 15 的召回已优于原 20。
DEFAULT_TOP_K = 15


class RecallArgs(BaseModel):
    query: str = Field(
        description=(
            "检索关键词，多个用空格分隔（如「胃脘胀满 嗳气 口苦」）。"
            "一句话里有多件事就分几次调用，每次只查一个主题；"
            "不要把整段病史贴进来。"
        )
    )
    top_k: int = Field(default=DEFAULT_TOP_K, ge=1, le=50, description="返回候选数上限")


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
    """返回按（名称档，RRF 票数）降序的 ``[{atom_id, name, score}]``。

    ``score`` 是 RRF 票数（不是 0–1 的归一值），只用于排序与调试，不对外暴露。

    排序键为 ``(-名称档, -票数)``：精确命中先露头，同档内按票数。
    名称档只做分层，不进融合分——它只在精确命中时给信号、差一字即归零，
    触发精度有限（实测 tier=2 中约 1/3 不是金标准），混进融合分会污染尺度。
    """
    if not (query or "").strip():
        return []          # 空查询不返回"全部 0 票"的整张表；handler 另有 empty_query 拦截
    terms = split_terms(query) or [query]
    atoms = [a for a in repo.atoms().values() if a["id"].startswith("L1-S")]
    names = [a["name"] for a in atoms]
    if not names:
        return []

    votes = dict.fromkeys(names, 0.0)
    tiers = dict.fromkeys(names, 0)

    for term in terms:
        # 两路各出一个名次，只对名次做倒数求和：尺度无关，单调变换不变
        for weight, scores in (
            (_W_SEM, semantic_scores(term, repo, embedder)),
            (_W_LEX, lex_scores(term, repo)),
        ):
            if not scores:
                continue
            order = sorted(names, key=lambda n: -scores.get(n, 0.0))
            for rank, name in enumerate(order, 1):
                votes[name] += weight / rank

        compact = _compact(term)
        for name in names:
            tier = _name_tier(compact, _compact(name))
            if tier > tiers[name]:
                tiers[name] = tier

    ranked = sorted(names, key=lambda n: (-tiers[n], -votes[n]))
    by_name = {a["name"]: a["id"] for a in atoms}
    return [
        {"atom_id": by_name[name], "name": name, "score": round(votes[name], 4)}
        for name in ranked[:top_k]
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
