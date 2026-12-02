"""档位辨证（steps.diagnose）的机制锁定。

不依赖真实发布包：用最小 FakeRepo 内联构造证型/原子数据，锁定原型的判据规则：

1. 主症≥2 且 次症≥2 → confirmed；主症 2、次症 0 → suspected；
   主症 1、次症 0 → excluded，且要给出 missing_for_confirm。
2. ``match="any"``：析取项（「舌淡或红」）命中其一即满足。
3. 多模态 cap：同一证据以 ``tongue_model`` 来源进入时按 recognition_cap 打折，
   t_ratio 低于自述来源。
"""

from __future__ import annotations

import pytest

from tcm_inference.domain.result import DiagnosisSnapshot
from tcm_inference.steps.diagnose import diagnose
from tcm_inference.text.types import SymptomHit


class FakeRepo:
    """只实现 diagnose 需要的仓储方法。"""

    def __init__(self, *, syndromes, groups=None, atoms=None):
        self._syndromes = syndromes
        self._groups = groups or {}
        self._atoms = atoms or {}

    @property
    def atom_groups(self):
        return self._groups

    def syndromes(self):
        return self._syndromes

    def atoms(self):
        return self._atoms

    def atom(self, atom_id):
        return self._atoms[atom_id]


def _atom(atom_id: str, name: str, cap: float = 1.0) -> dict:
    return {"id": atom_id, "name": name, "recognition_cap": cap}


def _item(text: str, *atoms: str) -> dict:
    return {"text": text, "alternatives": [{"atom": a} for a in atoms]}


def _spec(text: str, *atoms: str, match: str = "all") -> dict:
    spec = {"text": text, "atoms": list(atoms)}
    if match != "all":
        spec["match"] = match
    return spec


def _syndrome(
    *,
    sid: str = "S-01",
    name: str = "测试证",
    primary: list[dict],
    secondary: list[dict],
    color: dict,
    coating: dict,
    pulse: dict,
    shape: dict | None = None,
) -> dict:
    tongue = {"color": color, "coating": coating}
    if shape is not None:
        tongue["shape"] = shape
    return {
        "id": sid,
        "name": name,
        "primary": primary,
        "secondary": secondary,
        "tongue": tongue,
        "pulse": pulse,
    }


ATOMS = {
    "L1-S001": _atom("L1-S001", "胃脘痞满"),
    "L1-S002": _atom("L1-S002", "胃痛"),
    "L1-S003": _atom("L1-S003", "纳呆"),
    "L1-S004": _atom("L1-S004", "嗳气"),
    "L1-S005": _atom("L1-S005", "甲独有次症"),
    "L1-S006": _atom("L1-S006", "乙独有次症"),
    "L1-T001": _atom("L1-T001", "舌淡"),
    "L1-T002": _atom("L1-T002", "舌红"),
    "L1-T014": _atom("L1-T014", "苔白"),
    "L1-P001": _atom("L1-P001", "脉细"),
}


def _base_syndrome(**overrides) -> dict:
    kw = dict(
        primary=[_item("胃脘痞满", "L1-S001"), _item("胃痛", "L1-S002")],
        secondary=[_item("纳呆", "L1-S003"), _item("嗳气", "L1-S004")],
        color=_spec("舌淡", "L1-T001"),
        coating=_spec("苔白", "L1-T014"),
        pulse=_spec("脉细", "L1-P001"),
    )
    kw.update(overrides)
    return _syndrome(**kw)


def _hit(atom_id: str, name: str, source: str = "text") -> SymptomHit:
    return SymptomHit(atom_id=atom_id, name=name, source=source, confidence=1.0)


def _candidate(snapshot: DiagnosisSnapshot, name: str = "测试证"):
    for c in snapshot.candidates:
        if c.name == name:
            return c
    raise AssertionError(f"未找到证型 {name}")


def test_confirmed_two_primary_two_secondary():
    repo = FakeRepo(syndromes=[_base_syndrome()], atoms=ATOMS)
    hits = [
        _hit("L1-S001", "胃脘痞满"),
        _hit("L1-S002", "胃痛"),
        _hit("L1-S003", "纳呆"),
        _hit("L1-S004", "嗳气"),
    ]

    snap = diagnose(hits, repo)
    cand = _candidate(snap)

    assert (cand.m, cand.s) == (2, 2)
    assert cand.tier == "confirmed"
    assert snap.top is cand
    assert cand.missing_for_confirm == []


def test_two_primary_zero_secondary_is_suspected():
    repo = FakeRepo(syndromes=[_base_syndrome()], atoms=ATOMS)
    hits = [_hit("L1-S001", "胃脘痞满"), _hit("L1-S002", "胃痛")]

    cand = _candidate(diagnose(hits, repo))
    assert (cand.m, cand.s) == (2, 0)
    assert cand.tier == "suspected"


def test_one_primary_zero_secondary_is_excluded_with_followup():
    repo = FakeRepo(syndromes=[_base_syndrome()], atoms=ATOMS)
    hits = [_hit("L1-S001", "胃脘痞满")]

    snap = diagnose(hits, repo)
    cand = _candidate(snap)

    assert (cand.m, cand.s) == (1, 0)
    assert cand.tier == "excluded"
    assert snap.top is None
    assert cand.missing_for_confirm
    assert any("主症缺" in t for t in cand.missing_for_confirm)
    assert any("次症缺" in t for t in cand.missing_for_confirm)
    # 缺失项要能回灌成原子名，否则追问会变成未知 id
    unmet = [e for e in cand.evidence if e.kind in ("primary", "secondary") and not e.satisfied]
    assert any(e.missing for e in unmet)


def test_match_any_satisfied_by_one_atom():
    """「舌淡或红」命中其一即满足，不应要求两个原子同时出现。"""
    syn = _base_syndrome(
        primary=[],
        secondary=[],
        color=_spec("舌淡或红", "L1-T001", "L1-T002", match="any"),
    )
    repo = FakeRepo(syndromes=[syn], atoms=ATOMS)

    cand = _candidate(diagnose([_hit("L1-T001", "舌淡")], repo))
    color = next(e for e in cand.evidence if e.text == "舌淡或红")

    assert color.satisfied is True
    assert color.satisfied_by == ["L1-T001"]
    assert "L1-T002" in color.matched_atoms
    assert cand.t_ratio > 0


def test_multimodal_cap_lowers_t_ratio():
    """同一舌象证据：多模态来源按 recognition_cap=0.5 打折，t_ratio 低于自述。"""
    atoms = dict(ATOMS)
    atoms["L1-T001"] = _atom("L1-T001", "舌淡", cap=0.5)
    syn = _base_syndrome(primary=[], secondary=[])
    repo = FakeRepo(syndromes=[syn], atoms=atoms)

    text = _candidate(diagnose([_hit("L1-T001", "舌淡", source="text")], repo))
    model = _candidate(diagnose([_hit("L1-T001", "舌淡", source="tongue_model")], repo))

    assert text.t_ratio > model.t_ratio
    assert model.t_ratio == 0.2  # 0.5 / (0.5 + 1.0 + 1.0)


def test_group_reference_expands_to_atoms():
    """判据引用整组症状时，用仓储的原子组展开。"""
    syn = _base_syndrome(
        primary=[
            {"text": "胃脘痞满或疼痛", "alternatives": [{"group": "G-1"}]},
            _item("胃痛", "L1-S002"),
        ],
    )
    repo = FakeRepo(syndromes=[syn], groups={"G-1": ["L1-S001"]}, atoms=ATOMS)

    hits = [
        _hit("L1-S001", "胃脘痞满"),
        _hit("L1-S002", "胃痛"),
        _hit("L1-S003", "纳呆"),
        _hit("L1-S004", "嗳气"),
    ]
    cand = _candidate(diagnose(hits, repo))

    assert (cand.m, cand.s) == (2, 2)


def test_missing_group_is_a_hard_error():
    """组名在仓储里查不到时不能静默当空集：那项判据会永远不满足且无人察觉。"""
    syn = _base_syndrome(
        primary=[
            {"text": "胃脘痞满或疼痛", "alternatives": [{"group": "G-缺失"}]},
        ],
    )
    repo = FakeRepo(syndromes=[syn], atoms=ATOMS)

    with pytest.raises(KeyError):
        diagnose([_hit("L1-S001", "胃脘痞满")], repo)


def test_multiple_confirmed_is_composite_without_ranking():
    """两个证型同时 confirmed 即复合：不比较分数，列出各自独有未满足项。"""
    a = _base_syndrome(
        sid="S-A",
        name="甲证",
        secondary=[
            _item("纳呆", "L1-S003"),
            _item("嗳气", "L1-S004"),
            _item("甲独有次症", "L1-S005"),
        ],
    )
    b = _base_syndrome(
        sid="S-B",
        name="乙证",
        secondary=[
            _item("纳呆", "L1-S003"),
            _item("嗳气", "L1-S004"),
            _item("乙独有次症", "L1-S006"),
        ],
    )
    repo = FakeRepo(syndromes=[a, b], atoms=ATOMS)
    hits = [
        _hit("L1-S001", "胃脘痞满"),
        _hit("L1-S002", "胃痛"),
        _hit("L1-S003", "纳呆"),
        _hit("L1-S004", "嗳气"),
    ]

    snap = diagnose(hits, repo)
    assert [c.tier for c in snap.candidates] == ["confirmed", "confirmed"]
    assert snap.composite is not None
    assert snap.composite.syndrome_ids == ["S-A", "S-B"]
    assert snap.composite.names == ["甲证", "乙证"]
    assert "甲独有次症" in snap.composite.discriminators
    assert "乙独有次症" in snap.composite.discriminators
    # 旧字段不再写入
    assert snap.composite.primary_id is None
    assert snap.composite.gap is None


def test_single_confirmed_is_not_composite():
    repo = FakeRepo(syndromes=[_base_syndrome()], atoms=ATOMS)
    snap = diagnose(
        [_hit("L1-S001", "胃脘痞满"), _hit("L1-S002", "胃痛"),
         _hit("L1-S003", "纳呆"), _hit("L1-S004", "嗳气")],
        repo,
    )
    assert snap.candidates[0].tier == "confirmed"
    assert snap.composite is None


def test_need_matches_gap_and_zero_iff_confirmed():
    """need = 门槛缺口；need==0 当且仅当 confirmed。"""
    repo = FakeRepo(syndromes=[_base_syndrome()], atoms=ATOMS)
    ordered = ["L1-S001", "L1-S002", "L1-S003", "L1-S004"]
    names = {"L1-S001": "胃脘痞满", "L1-S002": "胃痛",
             "L1-S003": "纳呆", "L1-S004": "嗳气"}
    for n in range(5):
        cand = _candidate(diagnose([_hit(a, names[a]) for a in ordered[:n]], repo))
        assert cand.need == 4 - n
        assert (cand.need == 0) is (cand.tier == "confirmed")


def test_unreachable_syndrome_gets_none_and_sorts_last():
    """判据项少于门槛的证型永远补不到 confirmed：need=None，排最后。"""
    short = _base_syndrome(sid="S-SHORT", name="残证", primary=[_item("胃脘痞满", "L1-S001")])
    full = _base_syndrome(sid="S-FULL", name="全证")
    repo = FakeRepo(syndromes=[short, full], atoms=ATOMS)

    snap = diagnose([_hit("L1-S001", "胃脘痞满")], repo)
    short_cand = _candidate(snap, "残证")
    assert short_cand.need is None
    assert snap.candidates[-1].syndrome_id == "S-SHORT"


def test_sort_by_need_then_syndrome_id():
    """need 小的在前；同 need 按 syndrome_id 字典序。"""
    a = _base_syndrome(sid="S-B", name="乙证")
    b = _base_syndrome(sid="S-A", name="甲证")
    repo = FakeRepo(syndromes=[a, b], atoms=ATOMS)

    snap = diagnose([_hit("L1-S001", "胃脘痞满")], repo)
    # 两者 m=1、need=3，按 id 应为 S-A、S-B
    assert [c.syndrome_id for c in snap.candidates[:2]] == ["S-A", "S-B"]
    needs = [c.need for c in snap.candidates]
    assert needs == sorted(n for n in needs if n is not None)


def test_denied_criterion_is_not_a_gap():
    """患者否认的判据不算缺口，也不能再被追问；证型按剩余可补项判可达。"""
    hits = [
        _hit("L1-S001", "胃脘痞满"),
        _hit("L1-S002", "胃痛"),
        _hit("L1-S003", "纳呆"),
        _hit("L1-S004", "嗳气"),
    ]
    snap = diagnose(hits, FakeRepo(syndromes=[_base_syndrome()], atoms=ATOMS))
    assert snap.candidates[0].need == 0

    blocked = diagnose(
        hits,
        FakeRepo(syndromes=[_base_syndrome()], atoms=ATOMS),
        unavailable={"L1-S001", "L1-S002"},
    )
    cand = _candidate(blocked)
    assert cand.need is None       # 主症两项全被否认，证型不可达
    assert cand.blocked_for_confirm == ["胃脘痞满", "胃痛"]
    assert not cand.missing_for_confirm
