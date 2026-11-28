from ranking_support import ATOMS, FakeEmbedder, QUERY, StubRepo

from tcm_agent.tools.recall import rank_candidates


def test_tiers_are_strictly_ordered():
    rows = rank_candidates(QUERY, StubRepo(ATOMS, ("L1-S005",)),
                           FakeEmbedder(), top_k=20)
    order = [row["atom_id"] for row in rows]
    scores = [row["score"] for row in rows]

    assert order == ["L1-S001", "L1-S002", "L1-S003", "L1-S004", "L1-S005"]
    assert scores == sorted(scores, reverse=True)
    assert scores[0] >= 0.8                 # 名称原样命中
    assert 0.4 <= scores[1] <= 0.75         # 名称顺序命中
    assert scores[2] <= 0.2                 # 纯语义
    assert scores[3] <= 0.15                # 纯字面
    assert scores[4] == 0.0                 # 无信号常驻项


def test_without_embedder_degrades_to_name_and_bm25():
    rows = rank_candidates(QUERY, StubRepo(ATOMS, ("L1-S005",)), None, top_k=20)
    order = [row["atom_id"] for row in rows]

    assert order[:2] == ["L1-S001", "L1-S002"]
    assert order[-1] == "L1-S005"


def test_top_k_still_applies():
    rows = rank_candidates(QUERY, StubRepo(ATOMS), FakeEmbedder(), top_k=2)
    assert len(rows) == 2


def test_multiple_terms_are_unioned():
    """空格分隔的多个关键词各自召回后取并集。"""
    rows = rank_candidates("胃痛 心烦", StubRepo(ATOMS, ("L1-S005",)),
                           FakeEmbedder(), top_k=20)
    ids = [row["atom_id"] for row in rows]

    assert ids[:2] == ["L1-S001", "L1-S002"]   # 两个词各自原样命中
    assert ids[-1] == "L1-S005"                # 常驻项仍排最后
