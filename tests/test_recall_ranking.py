"""召回排序：名称档分层 + RRF 票数。

排序键是 ``(-名称档, -RRF 票数)``：名称档只做分层（精确命中先露头），
层内按「每个关键词 × 每个信号」的名次倒数求和排。断言只检查结构性质，
不硬编码具体票数——票数依赖 BM25 语料，改知识包就会变。
"""

from ranking_support import ATOMS, FakeEmbedder, QUERY, StubRepo

from tcm_agent.tools.recall import DEFAULT_TOP_K, RecallArgs, rank_candidates


def _repo():
    return StubRepo(ATOMS)


def test_exact_name_hit_ranks_first():
    """查询里原样出现的原子名，排在第一层。"""
    rows = rank_candidates(QUERY, _repo(), FakeEmbedder(), top_k=20)
    assert rows[0]["atom_id"] == "L1-S001"          # 「胃痛」原样命中


def test_ordered_name_hit_ranks_above_pure_semantic():
    """名称顺序命中的排在纯语义命中的前面，即使语义分相同。"""
    rows = rank_candidates(QUERY, _repo(), FakeEmbedder(), top_k=20)
    assert rows[1]["atom_id"] == "L1-S002"          # 「心烦」字按序出现


def test_within_layer_sorted_by_votes():
    """同一层内按 RRF 票数降序。"""
    rows = rank_candidates(QUERY, _repo(), FakeEmbedder(), top_k=20)
    tiers = {"L1-S001": 2, "L1-S002": 1}
    tail = [r for r in rows if r["atom_id"] not in tiers]
    votes = [r["score"] for r in tail]
    assert votes == sorted(votes, reverse=True)


def test_top_k_truncates():
    rows = rank_candidates(QUERY, _repo(), FakeEmbedder(), top_k=2)
    assert len(rows) == 2


def test_without_embedder_falls_back_to_name_and_bm25():
    """没有 embedder 时语义路缺席，名称分层与字面通路仍然工作。"""
    rows = rank_candidates(QUERY, _repo(), None, top_k=20)
    assert [r["atom_id"] for r in rows[:2]] == ["L1-S001", "L1-S002"]


def test_each_term_contributes_votes():
    """两个关键词各自命中一个原子，两者都该进前二。"""
    rows = rank_candidates("胃痛 心烦", _repo(), FakeEmbedder(), top_k=20)
    assert {r["atom_id"] for r in rows[:2]} == {"L1-S001", "L1-S002"}


def test_empty_query_returns_empty():
    assert rank_candidates("", _repo(), FakeEmbedder(), top_k=20) == []


def test_default_top_k_is_15():
    """候选默认 15 条：窗口过大会让模型难选，实测 15 已优于原 20。"""
    assert DEFAULT_TOP_K == 15
    assert RecallArgs.model_fields["top_k"].default == 15


def test_tiers_never_decrease_down_the_list():
    """核心不变量：名称档沿列表单调不增，票数再高也不能越过上一层。"""
    from tcm_agent.tools.recall import _compact, _name_tier

    rows = rank_candidates(QUERY, _repo(), FakeEmbedder(), top_k=20)
    compact = _compact(QUERY)
    tiers = [_name_tier(compact, _compact(r["name"])) for r in rows]
    assert tiers == sorted(tiers, reverse=True)
