from ranking_support import ATOMS, FakeEmbedder, QUERY, StubRepo

from tcm_inference.text.shortlist import lex_scores, semantic_scores


def test_semantic_scores_use_query_vector():
    repo = StubRepo(ATOMS)
    scores = semantic_scores(QUERY, repo, FakeEmbedder())

    assert scores["心烦"] == 1.0
    assert scores["烦躁"] == 1.0
    assert scores["胃痛"] == 0.0


def test_semantic_scores_without_embedder():
    assert semantic_scores(QUERY, StubRepo(ATOMS), None) == {}


def test_lex_scores_are_normalized_bm25():
    scores = lex_scores(QUERY, StubRepo(ATOMS))

    assert 0 < scores["痛症"] < 1          # 定义里有"胃痛"，字面命中
    assert scores["遇冷加重"] == 0.0        # 与查询无 2-gram 交集
    assert all(0 <= value < 1 for value in scores.values())


def test_lex_scores_without_bigrams():
    assert lex_scores("胃", StubRepo(ATOMS)) == {}
