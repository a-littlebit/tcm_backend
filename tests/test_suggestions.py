"""建议原子：四档排序逐档验证、group 展开、撞车去重、否认过滤、返回名字。

每个用例都只用唯一的 syndrome_id / 原子组合构造唯一正确答案，
断言一律是精确等值，不用 ``x == a or x == b``。
"""

from __future__ import annotations

from tcm_inference.suggestions import suggest_next_atoms


def _state(active=(), denied=()):
    from tcm_inference.domain.state import InferenceState
    from tcm_inference.domain.evidence import Evidence

    s = InferenceState(session_id="t")
    for aid in active:
        s = s.with_evidence(Evidence(atom_id=aid, source="agent", confidence=1.0))
    for aid in denied:
        s = s.with_evidence(Evidence(
            atom_id=aid, source="agent", confidence=1.0,
            status="denied_by_agent",
        ))
    return s


class Repo:
    def __init__(self, syndromes, groups=None, names=None):
        self._syndromes = syndromes
        self._groups = groups or {}
        self._names = names or {a: f"name-{a}" for a in ("A", "B", "C", "D", "E", "F")}

    @property
    def syndromes(self):
        return self._syndromes

    @property
    def atom_groups(self):
        return self._groups

    def atoms(self):
        return {aid: {"name": n} for aid, n in self._names.items()}


def _syn(sid, primary, secondary):
    return {
        "id": sid,
        "name": sid,
        "primary": [
            {"no": i + 1, "alternatives": [{"atom": a} for a in alts]}
            for i, alts in enumerate(primary)
        ],
        "secondary": [
            {"no": i + 1, "alternatives": [{"atom": a} for a in alts]}
            for i, alts in enumerate(secondary)
        ],
    }


def _group_syn(sid, primary, secondary):
    return {
        "id": sid,
        "name": sid,
        "primary": [
            {"no": i + 1, "alternatives": [{"group": g} for g in gs]}
            for i, gs in enumerate(primary)
        ],
        "secondary": [
            {"no": i + 1, "alternatives": [{"group": g} for g in gs]}
            for i, gs in enumerate(secondary)
        ],
    }


def test_added_primary_count_wins():
    """第一档：已添加主症判据数多者胜（次症数相同）。"""
    repo = Repo([
        _syn("S-1", [["A", "B"], ["C", "D"]], [["E", "F"]]),
        _syn("S-2", [["C", "D"]], [["E", "F"]]),
    ])
    assert suggest_next_atoms(_state(active=["A", "C"]), repo, ["A", "C"]) == [
        "name-B", "name-E",
    ]


def test_added_secondary_count_breaks_primary_tie():
    """第二档：主症数相同，已添加次症判据数多者胜。"""
    repo = Repo([
        _syn("S-1", [["A", "B"]], [["C", "D"], ["E", "F"]]),
        _syn("S-2", [["A", "B"]], [["C", "F"]]),
    ])
    assert suggest_next_atoms(
        _state(active=["A", "C", "E"]), repo, ["A", "C", "E"]
    ) == ["name-B", "name-D"]


def test_fewer_denied_primary_wins():
    """第三档：前两档相同，已否认主症判据数少者胜。"""
    repo = Repo([
        _syn("S-1", [["A", "B"]], [["C", "D"]]),
        _syn("S-2", [["A", "E"]], [["C", "F"]]),
    ])
    assert suggest_next_atoms(
        _state(active=["A", "C"], denied=["E"]), repo, ["A", "C"]
    ) == ["name-B", "name-D"]


def test_fewer_denied_secondary_wins():
    """第四档：前三档相同，已否认次症判据数少者胜。"""
    repo = Repo([
        _syn("S-1", [["A", "B"]], [["C", "D"]]),
        _syn("S-2", [["A", "B"]], [["C", "E"]]),
    ])
    assert suggest_next_atoms(
        _state(active=["A", "C"], denied=["E"]), repo, ["A", "C"]
    ) == ["name-B", "name-D"]


def test_syndrome_id_tiebreak():
    """第五档：四档全同，syndrome_id 字典序小者胜（列表顺序故意倒置）。"""
    repo = Repo([
        _syn("S-2", [["A", "E"]], [["C", "F"]]),
        _syn("S-1", [["A", "B"]], [["C", "D"]]),
    ])
    assert suggest_next_atoms(_state(active=["A", "C"]), repo, ["A", "C"]) == [
        "name-B", "name-D",
    ]


def test_group_reference_expands_for_pool_and_pick():
    """group 引用：候选识别与取原子都展开 repo.atom_groups。"""
    repo = Repo(
        [_group_syn("S-1", [["G-add"]], [["G-pick"]])],
        groups={"G-add": ["A", "B"], "G-pick": ["C", "D"]},
    )
    assert suggest_next_atoms(_state(active=["A"]), repo, ["A"]) == [
        "name-B", "name-C",
    ]


def test_dedup_and_boundaries():
    """主次撞车只留一条；全已添加/已否认与 added=[] 返回空；返回名字而非 id。"""
    collision = Repo([_syn("S-1", [["A", "B"]], [["A", "B"]])])
    assert suggest_next_atoms(_state(active=["A"]), collision, ["A"]) == ["name-B"]

    exhausted = Repo([_syn("S-1", [["A", "B"]], [["C", "D"]])])
    assert suggest_next_atoms(
        _state(active=["A", "B"], denied=["C", "D"]), exhausted, ["A", "B"]
    ) == []
    assert suggest_next_atoms(_state(active=["A", "C"]), exhausted, []) == []

    named = Repo(
        [_syn("S-1", [["A", "B"]], [["C", "D"]])],
        names={"A": "胃痛", "B": "喜寒", "C": "纳呆", "D": "乏力"},
    )
    assert suggest_next_atoms(
        _state(active=["A", "C"]), named, ["A", "C"]
    ) == ["喜寒", "乏力"]
