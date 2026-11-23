"""文本匹配层（matcher）的机制锁定。

不依赖真实发布包：用最小 FakeRepo 提供 term_index / pattern_list / atom。
锁定的是机制而非特例：
- 精确命中与虚词剥离后仍命中
- 否定不命中、否定被转折推翻
- 模糊匹配的端字护栏（`嘴里发` 不得对上 `嘴里发干`）
- 分句边界不被跨越
- L2 允许更长的表述覆盖较短的命中
- 证据分级：只有 >= 0.85 才算「确证」
"""

from __future__ import annotations

import re

from tcm_inference.text.matcher import (
    CONF_DEFILLER,
    CONF_EXACT,
    CONF_FUZZY,
    CONF_PATTERN,
    from_text,
)


class FakeRepo:
    """只实现 matcher 需要的三个仓储方法。"""

    def __init__(self, terms: dict, patterns=(), names: dict | None = None):
        # 仓储契约：同词按置信度降序
        self._index = {
            term: sorted(bucket, key=lambda x: -x[1])
            for term, bucket in terms.items()
        }
        self._patterns = list(patterns)
        self._names = dict(names or {})

    def term_index(self):
        return self._index

    def pattern_list(self):
        return self._patterns

    def atom(self, atom_id):
        return {"id": atom_id, "name": self._names.get(atom_id, atom_id)}


def hits(text: str, repo: FakeRepo):
    return from_text(text, repo)


def atoms(text: str, repo: FakeRepo) -> set[str]:
    return {h.atom_id for h in hits(text, repo)}


def test_exact_hit():
    repo = FakeRepo({"胃胀": [("A-ZHANG", 1.0)]}, names={"A-ZHANG": "胃胀"})
    got = hits("胃胀得厉害", repo)
    assert len(got) == 1
    h = got[0]
    assert h.atom_id == "A-ZHANG"
    assert h.name == "胃胀"
    assert h.source == "text"
    assert h.match == "exact"
    assert h.confidence == CONF_EXACT
    assert h.raw == "胃胀"
    assert h.span == (0, 2)
    assert h.is_confirmed


def test_filler_stripped_still_hits():
    """「老是/有点儿/也」被剥掉后仍能对上词表里的紧凑写法。"""
    repo = FakeRepo({"胃里胀": [("A-ZHANG", 1.0)]})
    got = hits("胃里老是有点儿胀", repo)
    assert len(got) == 1
    assert got[0].atom_id == "A-ZHANG"
    assert got[0].match == "defiller"
    assert got[0].confidence == CONF_DEFILLER

    repo2 = FakeRepo({"肋骨下面胀": [("A-XIE", 0.95)]})
    got2 = hits("两边肋骨下面也胀", repo2)
    assert [h.atom_id for h in got2] == ["A-XIE"]
    assert got2[0].match == "defiller"


def test_negated_symptom_not_hit():
    """「不想吃」里的「想吃」被否定词挡住，不能命中正向词。"""
    repo = FakeRepo({"想吃": [("A-EAT", 1.0)]})
    assert atoms("不想吃", repo) == set()
    assert atoms("想吃", repo) == {"A-EAT"}


def test_negation_overturned_by_stop_word():
    """「不是……，就是……」：转折词之后的症状不再被否定。"""
    repo = FakeRepo(
        {"不想吃": [("A-NOEAT", 1.0)]},
        patterns=[(re.compile("吃一点就胀"), "A-ZHANG")],
    )
    got = atoms("不是不想吃，就是吃一点就胀", repo)
    assert "A-NOEAT" not in got       # 「不想吃」被「不是」否定
    assert "A-ZHANG" in got           # 转折后的「胀」仍命中（模式层）

    # 同一分句内：转折词推翻否定
    repo2 = FakeRepo({"胃胀": [("A-ZHANG", 1.0)], "胃痛": [("A-TONG", 1.0)]})
    got2 = atoms("不是胃胀就是胃痛", repo2)
    assert "A-ZHANG" not in got2
    assert "A-TONG" in got2


def test_fuzzy_endpoint_guard():
    """残窗 `嘴里发` 不得对上 `嘴里发干`：首字与末字都必须命中。"""
    repo = FakeRepo({"嘴里发干": [("A-DRY", 1.0)]})
    assert atoms("嘴里发", repo) == set()
    assert atoms("嘴里发苦", repo) == set()
    assert atoms("嘴里发干", repo) == {"A-DRY"}


def test_match_does_not_cross_clause():
    """「大便干，肚子痛」不能拼出跨分句的长词，span 也不跨标点。"""
    repo = FakeRepo({
        "大便干": [("A-DA", 1.0)],
        "肚子痛": [("A-TONG", 1.0)],
        "大便干肚子痛": [("A-PHANTOM", 1.0)],
    })
    text = "大便干，肚子痛"
    got = hits(text, repo)
    got_atoms = {h.atom_id for h in got}
    assert got_atoms == {"A-DA", "A-TONG"}
    for h in got:
        assert "，" not in text[h.span[0]:h.span[1]]


def test_l2_longer_variant_wins_over_shorter():
    """「饿了吧又不想吃」要命中更长的表述，不能被「不想吃」独占。"""
    repo = FakeRepo({
        "不想吃": [("A-NOEAT", 1.0)],
        "饿了又不想吃": [("A-HUNGER", 0.95)],
    })
    got = hits("饿了吧又不想吃", repo)
    by_atom = {h.atom_id: h for h in got}
    assert "A-HUNGER" in by_atom
    assert by_atom["A-HUNGER"].match == "defiller"
    assert by_atom["A-HUNGER"].span == (0, 7)


def test_confidence_layers_and_confirmed():
    repo = FakeRepo(
        {
            "胃胀": [("A-EXACT", 1.0)],
            "胃里胀": [("A-DEFILLER", 1.0)],
            "两边肋骨下面胀": [("A-FUZZY", 0.95)],
        },
        patterns=[(re.compile("吃一点就胀"), "A-PATTERN")],
    )

    exact = hits("胃胀", repo)
    assert exact[0].confidence == CONF_EXACT and exact[0].is_confirmed

    de = hits("胃里老是有点儿胀", repo)
    assert de[0].confidence == CONF_DEFILLER and de[0].is_confirmed

    pat = [h for h in hits("吃一点就胀", repo) if h.atom_id == "A-PATTERN"]
    assert len(pat) == 1
    assert pat[0].match == "pattern"
    assert pat[0].confidence == CONF_PATTERN and pat[0].is_confirmed

    fuzzy = [h for h in hits("两边肋骨下面也发胀", repo) if h.atom_id == "A-FUZZY"]
    assert len(fuzzy) == 1
    assert fuzzy[0].match == "fuzzy"
    assert fuzzy[0].confidence == CONF_FUZZY
    assert not fuzzy[0].is_confirmed
