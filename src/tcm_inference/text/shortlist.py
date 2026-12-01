"""原子侧的检索打分：语义相似度与字面 BM25。

这里只提供**给原子打分**的能力，不负责挑候选、不切分句子：

- :func:`semantic_scores` —— 查询与每个原子的余弦（BGE 句向量，CLS + L2 归一）
- :func:`lex_scores` —— 段内字符 2-gram 的 BM25，归一到 ``bm25/(bm25+5)``

排序与融合在 :mod:`tcm_agent.tools.recall` 里做（RRF：只对名次做倒数求和）。
之所以不在这里预筛候选：召回工具收到的已经是 Agent 切好的短关键词，
再按「分句语义 top5 + 整句 top10」预筛既与工具约定冲突（实测关键词全是一段），
又会和调用方的打分重复算一遍 embedding。

字面通路用字符 2-gram 而不是分词：中文短句里分词错误会直接毁掉召回，
字粒度更稳；BM25 相对 Dice 的增益来自 IDF 与长度归一，且不需要额外依赖。
"""

from __future__ import annotations

import math
from collections import Counter
from typing import Any

# 切分符：标点与空白。2-gram 只在段内取，跨段不产生词对——
# 「胃 脘」里的「胃脘」是用户可能输入的，但「脘 痞」这种由拼接产生的词对
# 只会抬高分母、压低所有候选的分数，对排序没有任何信息量。
_SEPS = frozenset("，,。；;、！？!?\n\t 　（）()【】[]“”\"'：:")


def _atoms(repo: Any) -> list[dict]:
    """只取 ``L1-S*`` 问诊原子，保持仓储的插入顺序（即 KB 顺序）。"""
    return [a for a in repo.atoms().values() if a["id"].startswith("L1-S")]


def _sem_descriptor(atom: dict) -> str:
    """语义索引用的描述：名称 + 定义。

    不要往里塞口语词表 —— 实测把口语词拼进来会把向量拉糊。
    语义通路靠的是概念的语义位置，不是词表覆盖。
    """
    return f"{atom['name']}。{atom.get('definition') or ''}"


def _lex_parts(atom: dict) -> list[str]:
    """字面通路用的描述，按来源分段：名称、定义、口语说法各自独立。

    不把名称重复多次：``_char_terms`` 虽有词频，但重复只会制造跨段边界的
    噪声词对（``胃脘痞满 胃脘痞满`` 产出「满胃」这种谁都不会输入的组合）。
    """
    return [
        atom["name"],
        atom.get("definition") or "",
        *list(atom.get("colloquial") or []),
    ]


def _segments(text: str) -> list[str]:
    out: list[str] = []
    buf: list[str] = []
    for ch in text:
        if ch in _SEPS:
            if buf:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return out


def _char_terms(parts: list[str]) -> list[str]:
    """段内 2-gram 的**词项序列**（保留重复，供 BM25 统计词频）。"""
    out: list[str] = []
    for p in parts:
        for seg in _segments(p):
            out += [seg[i : i + 2] for i in range(len(seg) - 1)]
    return out


class _BM25:
    """语料只有几十篇的极简 BM25（k1=1.5, b=0.75）。

    用字符 2-gram 当词项而非分词：中文短句里分词错误会直接毁掉召回，
    字粒度更稳；BM25 相对 Dice 的增益来自 IDF 与长度归一，且无需额外依赖。
    """

    def __init__(self, docs: list[list[str]]) -> None:
        self.docs = [Counter(d) for d in docs]
        self.N = len(docs)
        self.dl = [sum(c.values()) or 1 for c in self.docs]
        self.avgdl = sum(self.dl) / max(1, self.N)
        df: Counter[str] = Counter()
        for c in self.docs:
            df.update(c.keys())
        self.df = df
        self.k1, self.b = 1.5, 0.75

    def score(self, i: int, q: list[str]) -> float:
        c, dl, s = self.docs[i], self.dl[i], 0.0
        for t in q:
            f = c.get(t, 0)
            if not f:
                continue
            idf = math.log((self.N - self.df[t] + 0.5) / (self.df[t] + 0.5) + 1.0)
            s += idf * f * (self.k1 + 1) / (
                f + self.k1 * (1 - self.b + self.b * dl / self.avgdl)
            )
        return s


_LEX_INDEX: dict[tuple[str, ...], tuple[list[dict], _BM25]] = {}


def _lex_index(repo: Any) -> tuple[list[dict], _BM25]:
    atoms = _atoms(repo)
    key = tuple(a["id"] for a in atoms)
    hit = _LEX_INDEX.get(key)
    if hit is None:
        hit = (atoms, _BM25([_char_terms(_lex_parts(a)) for a in atoms]))
        _LEX_INDEX[key] = hit
    return hit


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


_VECS: dict[tuple[tuple[str, ...], int], tuple[Any, list[str], list[list[float]]]] = {}


def _vectors(repo: Any, embedder: Any) -> tuple[list[str], list[list[float]]]:
    """原子向量按 (原子集合, embedder 实例) 缓存，避免每轮重算。

    缓存里同时存 embedder 引用并用 ``is`` 校验，防止 id 复用导致串味。
    """
    atoms = _atoms(repo)
    key = (tuple(a["id"] for a in atoms), id(embedder))
    hit = _VECS.get(key)
    if hit is not None and hit[0] is embedder:
        return hit[1], hit[2]
    names = [a["name"] for a in atoms]
    mat = [
        [float(x) for x in row]
        for row in embedder.embed_documents([_sem_descriptor(a) for a in atoms])
    ]
    _VECS[key] = (embedder, names, mat)
    return names, mat


def semantic_scores(
    query: str, repo: Any, embedder: Any | None
) -> dict[str, float]:
    """返回 ``{原子名: 0..1 语义相似度}``；embedder 为空时返回空表。"""
    if embedder is None or not query:
        return {}
    names, matrix = _vectors(repo, embedder)
    vector = embedder.embed_query(query)
    return {
        name: max(0.0, _cosine(row, vector))
        for name, row in zip(names, matrix)
    }


def lex_scores(text: str, repo: Any) -> dict[str, float]:
    """返回 ``{原子名: bm25/(bm25+5)}``，复用 :func:`_lex_index` 的字面索引。

    5 是按当前知识包约百个原子的量级取的饱和常数；原子数大幅增长后需重标。
    """
    terms = _char_terms([text])
    if not terms:
        return {}
    atoms, bm = _lex_index(repo)
    out: dict[str, float] = {}
    for i, atom in enumerate(atoms):
        value = bm.score(i, terms)
        out[atom["name"]] = value / (value + 5)
    return out
