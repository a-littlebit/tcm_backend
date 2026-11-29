"""症状禁忌的触发口径：只认原子、证型 id 与患者档案。"""

from __future__ import annotations

from tcm_inference.domain.profile import PatientProfile
from tcm_inference.safety import _check_symptom_taboo, _triggered


def _rule(**kw):
    base = {"id": "TB-X", "trigger_type": "symptom", "normalized": [], "herbs": []}
    base.update(kw)
    return base


def test_symptom_rule_ignores_free_text() -> None:
    rule = _rule(trigger_type="symptom", l1_ids=["L1-S012"], normalized=["呕吐"])
    assert _triggered(rule, PatientProfile(), {"L1-S012"}, "") is True
    assert _triggered(rule, PatientProfile(), set(), "") is False


def test_syndrome_rule_uses_id_not_name() -> None:
    rule = _rule(trigger_type="syndrome", syndrome_ids=["S-05"], raw_symptoms=["脾胃虚寒"])
    assert _triggered(rule, PatientProfile(), set(), "S-05") is True
    assert _triggered(rule, PatientProfile(), set(), "S-99") is False


def test_profile_rule_reads_conditions() -> None:
    rule = _rule(trigger_type="profile", normalized=["高血压"])
    assert _triggered(rule, PatientProfile(conditions=["高血压 10 年"]), set(), "") is True
    assert _triggered(rule, PatientProfile(), set(), "") is False


def test_demographic_profile_rule_uses_flags() -> None:
    rule = _rule(trigger_type="profile", normalized=["妊娠"])
    assert _triggered(rule, PatientProfile(pregnant=True), set(), "") is True


def test_unknown_trigger_type_returns_false() -> None:
    rule = _rule(trigger_type="history", normalized=["胃病"])
    assert _triggered(rule, PatientProfile(conditions=["胃病"]), set(), "") is False


class _TabooRepo:
    """只提供症状禁忌需要的两个接口。"""

    def __init__(self, rules: list[dict]) -> None:
        self._safety = {"symptom_taboo": {"rules": rules}}

    def meta(self, key: str) -> dict:
        if key == "safety":
            return self._safety
        raise KeyError(key)

    def resolve_herb(self, name: str) -> str:
        return name


class _Formula:
    composition = ["麻黄"]


def test_unknown_trigger_type_is_reported_as_warning() -> None:
    repo = _TabooRepo([
        _rule(trigger_type="history", normalized=["胃病"], herbs=["麻黄"])
    ])

    findings = _check_symptom_taboo(
        repo, _Formula(), PatientProfile(conditions=["胃病"]), set(), ""
    )

    assert findings == [("warn", "TB-X 的 trigger_type=history 未识别，已跳过")]
