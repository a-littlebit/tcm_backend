"""短清单召回：把问诊原子裁到约 28 个，供 LLM 精排。

为什么需要它
------------
全量原子名称表占 prompt 很大一块，裁剪能省一半以上，但**裁剪会变成下游的
召回上限** —— 清单里没有的原子，LLM 再强也标不出来。所以这里的唯一 KPI 是
recall，不是精度。

三路并集 + 一类常驻
------------------
- **分句语义**按子句各取 top5：`心里一烦` 与 `胃那块就堵` 关心的是不同原子。
- **整句语义**取 top10：长句里多主题时，句向量容易被最长分句带偏，故分句为主。
- **整句字面**用段内字符 2-gram + BM25：与语义失败的地方不同，并集后显著提升。
- **修饰原子常驻**：情志/遇冷/餐后/泻后痛减/喜温喜按这类因果修饰最容易触发、
  又最容易被语义召回漏掉，数量少、代价低，全部常驻。
- 三路取并集而不是加权融合：失败集合几乎不重叠，并集更稳且无需调权重。

依赖
----
语义通路只依赖注入的 :class:`Embedder`。未注入时**只走字面 + 修饰常驻**，
不抛错、不加载模型 —— 调用方可先跑轻量通路，Task 12 再接 ONNX 实现。
"""

from __future__ import annotations

import math
from collections import Counter

from ..graph.repository import KnowledgeRepository
from ..retrieval.embeddings import Embedder

# 分句语义：每个分句取几个
K_CLAUSE = 5
# 整句语义：取几个
K_SENT = 10
# 字面通路：取几个。BM25 换成段内 2-gram 后 R@8 已高于原 2-gram+Dice 的 R@10。
K_LEX = 8

# 切分符：标点与空白。2-gram 只在段内取，跨段不产生词对——
# 「胃 脘」里的「胃脘」是用户可能输入的，但「脘 痞」这种由拼接产生的词对
# 只会抬高分母、压低所有候选的分数，对排序没有任何信息量。
_SEPS = frozenset("，,。；;、！？!?\n\t 　（）()【】[]“”\"'：:")


def _atoms(repo: KnowledgeRepository) -> list[dict]:
    """只取 ``L1-S*`` 问诊原子，保持仓储的插入顺序（即 KB 顺序）。"""
    return [a for a in repo.atoms().values() if a["id"].startswith("L1-S")]


def _modifier_names(repo: KnowledgeRepository) -> list[str]:
    """修饰类原子：``pattern_list`` 里出现过的原子，反查名称。

    只保留问诊原子（``L1-S*``）中的名称，避免把非短清单原子带进结果；
    重复的 atom_id 只取一次，顺序按 pattern_list。
    """
    known = {a["name"] for a in _atoms(repo)}
    out: list[str] = []
    seen: set[str] = set()
    for _pattern, atom_id in repo.pattern_list():
        if atom_id in seen:
            continue
        seen.add(atom_id)
        name = repo.atom(atom_id)["name"]
        if name in known:
            out.append(name)
    return out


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


def _bigrams(text: str | list[str]) -> set[str]:
    """段内字符 2-gram 的并集；单字段不产生 gram。

    接受 str 或分段列表。分段之间不做拼接：``["舌淡", "舌质淡白"]``
    只产出「舌淡/舌质/质淡/淡白」，不会拼出跨段的「淡舌」。
    """
    parts = [text] if isinstance(text, str) else list(text)
    out: set[str] = set()
    for p in parts:
        for seg in _segments(p):
            if len(seg) >= 2:
                out |= {seg[i : i + 2] for i in range(len(seg) - 1)}
    return out


def _char_terms(parts: list[str]) -> list[str]:
    """段内 2-gram 的**词项序列**（保留重复，供 BM25 统计词频）。

    与 ``_bigrams`` 的区别是后者返回 set：Dice 只关心「有没有」，
    BM25 还需要「出现几次」与文档长度归一。
    """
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


def _lex_index(repo: KnowledgeRepository) -> tuple[list[dict], _BM25]:
    atoms = _atoms(repo)
    key = tuple(a["id"] for a in atoms)
    hit = _LEX_INDEX.get(key)
    if hit is None:
        hit = (atoms, _BM25([_char_terms(_lex_parts(a)) for a in atoms]))
        _LEX_INDEX[key] = hit
    return hit


def lex_rank(
    text: str, repo: KnowledgeRepository, k: int = K_LEX
) -> list[str]:
    """字面通路：段内字符 2-gram + BM25，返回前 k 个原子名。

    查询无 2-gram（全是单字）时返回空——让语义通路兜底，
    而不是在「所有分数都是 0」时随便取前 k 个。
    """
    q = _char_terms([text])
    if not q:
        return []
    atoms, bm = _lex_index(repo)
    scored = sorted(
        ((bm.score(i, q), atoms[i]["name"]) for i in range(len(atoms))),
        reverse=True,
    )
    return [n for _, n in scored[:k]]


def _clauses(text: str) -> list[str]:
    """按标点切分句，用于分句语义。"""
    seps = "，,。；;、！？!?\n\t 　"
    out: list[str] = []
    buf: list[str] = []
    for ch in text:
        if ch in seps:
            if buf:
                out.append("".join(buf))
                buf = []
        else:
            buf.append(ch)
    if buf:
        out.append("".join(buf))
    return out


def _cosine(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)


def _top_k(
    names: list[str], mat: list[list[float]], vec: list[float], k: int
) -> list[str]:
    """余弦相似度取 top-k，同分按原序稳定。"""
    scored = [(_cosine(row, vec), i) for i, row in enumerate(mat)]
    scored.sort(reverse=True)
    return [names[i] for _, i in scored[:k]]


_VECS: dict[tuple[tuple[str, ...], int], tuple[Embedder, list[str], list[list[float]]]] = {}


def _vectors(
    repo: KnowledgeRepository, embedder: Embedder
) -> tuple[list[str], list[list[float]]]:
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


def build(
    text: str,
    repo: KnowledgeRepository,
    embedder: Embedder | None = None,
    k_lex: int = K_LEX,
) -> list[str]:
    """返回短清单（名称，按 KB 顺序，无重复）。

    ``embedder is None`` 时只走字面 + 修饰常驻，不抛错；注入后额外叠加
    分句语义 top5 与整句语义 top10。三路取并集，修饰原子始终常驻。
    """
    atoms = _atoms(repo)
    picked: set[str] = set(_modifier_names(repo))

    if embedder is not None and text:
        names, mat = _vectors(repo, embedder)
        # 分句语义
        for c in _clauses(text):
            picked |= set(_top_k(names, mat, embedder.embed_query(c), K_CLAUSE))
        # 整句语义
        picked |= set(_top_k(names, mat, embedder.embed_query(text), K_SENT))

    # 整句字面（段内字符 2-gram + BM25）
    picked |= set(lex_rank(text, repo, k=k_lex))

    return [a["name"] for a in atoms if a["name"] in picked]


def semantic_scores(
    query: str, repo: KnowledgeRepository, embedder: Embedder | None
) -> dict[str, float]:
    """返回 ``{原子名: 0..1 语义相似度}``；embedder 为空时返回空表。

    复用 :func:`_vectors` 的原子向量缓存，避免与 build() 各算一遍。
    """
    if embedder is None or not query:
        return {}
    names, matrix = _vectors(repo, embedder)
    vector = embedder.embed_query(query)
    return {
        name: max(0.0, _cosine(row, vector))
        for name, row in zip(names, matrix)
    }


def lex_scores(text: str, repo: KnowledgeRepository) -> dict[str, float]:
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
