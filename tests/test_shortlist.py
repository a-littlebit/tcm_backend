"""短清单召回（BM25 字面 + 可注入语义 + 修饰常驻）的机制锁定。

用最小 FakeRepo 提供 atoms / atom / pattern_list，FakeEmbedder 返回按字符
分桶的确定性向量。锁定的行为：
- 口语说法能把问诊原子排到首位；
- 单字组成的查询不成 2-gram，字面返回空；
- 无 embedder 时不报错，字面 + 修饰常驻照常工作；
- 有 embedder 时结果是三路并集，按 KB 顺序、无重复。
"""

from __future__ import annotations

import math
import re

from tcm_inference.text.shortlist import (
    K_CLAUSE,
    K_SENT,
    _clauses,
    _modifier_names,
    build,
    lex_rank,
)

# 8 个问诊原子，KB 顺序即列表顺序。
ATOMS = [
    {
        "id": "L1-S001",
        "name": "胃脘痞满",
        "definition": "胃部痞塞满闷，按之不痛",
        "colloquial": ["胃里堵得慌"],
    },
    {
        "id": "L1-S002",
        "name": "胃脘胀满",
        "definition": "胃脘部胀满不适",
        "colloquial": ["胃胀"],
    },
    {"id": "L1-S003", "name": "遇冷加重", "definition": "受凉或进冷食后症状加重"},
    {"id": "L1-S004", "name": "情志不畅加重", "definition": "情绪波动时症状加重"},
    {
        "id": "L1-S005",
        "name": "口干",
        "definition": "口中干燥少津",
        "colloquial": ["嘴里干"],
    },
    {
        "id": "L1-S006",
        "name": "大便溏",
        "definition": "大便稀薄不成形",
        "colloquial": ["拉稀"],
    },
    {"id": "L1-S007", "name": "乏力", "definition": "疲倦无力"},
    {"id": "L1-S008", "name": "胃痛", "definition": "胃脘部疼痛"},
]


class FakeRepo:
    """只实现 shortlist 需要的三个仓储方法。"""

    def __init__(self, atoms=ATOMS, patterns=()):
        self._atoms = {a["id"]: a for a in atoms}
        self._patterns = list(patterns)

    def atoms(self) -> dict[str, dict]:
        return self._atoms

    def atom(self, atom_id: str) -> dict:
        return self._atoms[atom_id]

    def pattern_list(self):
        return self._patterns


class FakeEmbedder:
    """按字符分桶的确定性向量：相同字命中同一维，字面越重合越相近。"""

    dim = 16

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for ch in text:
            v[ord(ch) % self.dim] += 1.0
        return v

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)


def make_repo() -> FakeRepo:
    patterns = [
        (re.compile(r"遇冷|受凉|着凉"), "L1-S003"),
        (re.compile(r"生气|着急|紧张"), "L1-S004"),
        # 重复的 atom 只应常驻一次
        (re.compile(r"遇冷"), "L1-S003"),
    ]
    return FakeRepo(patterns=patterns)


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


def _topk(names, mat, vec, k) -> set[str]:
    scored = sorted(
        ((_cosine(row, vec), i) for i, row in enumerate(mat)), reverse=True
    )
    return {names[i] for _, i in scored[:k]}


def test_lex_rank_colloquial_first():
    repo = make_repo()
    names = lex_rank("胃里堵得慌", repo)
    assert names[0] == "胃脘痞满"


def test_single_char_query_returns_empty():
    repo = make_repo()
    # 空格切开的单字段不成 2-gram，字面通路必须返回空
    assert lex_rank("胃 脘 痞 满", repo) == []


def test_build_without_embedder_keeps_modifiers():
    repo = make_repo()
    got = build("胃里堵得慌", repo, k_lex=3)
    assert isinstance(got, list)
    assert "遇冷加重" in got
    assert "情志不畅加重" in got


def test_build_single_char_text_only_modifiers():
    repo = make_repo()
    # 一字一段：字面无候选，语义未注入，只剩修饰常驻，且按 KB 顺序
    assert build("胃", repo) == ["遇冷加重", "情志不畅加重"]


def test_build_union_with_embedder_in_kb_order():
    repo = make_repo()
    emb = FakeEmbedder()
    text = "胃里堵得慌，遇冷加重"

    got = build(text, repo, embedder=emb, k_lex=3)

    # 独立重算三路并集（语义部分用同一个 FakeEmbedder 的余弦）
    names = [a["name"] for a in ATOMS]
    mat = emb.embed_documents(
        [f"{a['name']}。{a.get('definition') or ''}" for a in ATOMS]
    )
    expected = set(_modifier_names(repo)) | set(lex_rank(text, repo, k=3))
    for clause in _clauses(text):
        expected |= _topk(names, mat, emb.embed_query(clause), K_CLAUSE)
    expected |= _topk(names, mat, emb.embed_query(text), K_SENT)

    assert got == [n for n in names if n in expected]
    assert len(got) == len(set(got))
    assert got.count("遇冷加重") == 1

    # 语义通路确实带来了字面与常驻之外的原子
    without = build(text, repo, k_lex=3)
    assert "乏力" not in without
    assert "乏力" in got
    assert len(got) > len(without)
