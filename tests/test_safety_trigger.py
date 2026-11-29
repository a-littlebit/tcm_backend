"""症状禁忌的触发口径：只认原子、证型 id 与患者档案。"""

from __future__ import annotations

from tcm_inference.domain.profile import PatientProfile
from tcm_inference.safety import _check_taboo_rules, _rule_triggered


def _rule(**kw):
    base = {
        "rule_id": "TB-X",
        "trigger_type": "symptom",
        "normalized": [],
        "triggers": [],
    }
    base.update(kw)
    return base


def test_symptom_rule_ignores_free_text() -> None:
    rule = _rule(
        trigger_type="symptom",
        triggers=[{"kind": "atom", "id": "L1-S012"}],
        normalized=["呕吐"],
    )
    assert _rule_triggered(rule, PatientProfile(), {"L1-S012"}, "") is True
    assert _rule_triggered(rule, PatientProfile(), set(), "") is False


def test_syndrome_rule_uses_id_not_name() -> None:
    rule = _rule(
        trigger_type="syndrome",
        triggers=[{"kind": "syndrome", "id": "S-05"}],
        normalized=["脾胃虚寒"],
    )
    assert _rule_triggered(rule, PatientProfile(), set(), "S-05") is True
    assert _rule_triggered(rule, PatientProfile(), set(), "S-99") is False
    assert _rule_triggered(rule, PatientProfile(), set(), "") is False


def test_profile_rule_reads_conditions() -> None:
    rule = _rule(trigger_type="profile", normalized=["高血压"])
    assert _rule_triggered(
        rule, PatientProfile(conditions=["高血压 10 年"]), set(), ""
    ) is True
    assert _rule_triggered(rule, PatientProfile(), set(), "") is False


def test_demographic_profile_rule_uses_flags() -> None:
    rule = _rule(trigger_type="profile", normalized=["妊娠"])
    assert _rule_triggered(rule, PatientProfile(pregnant=True), set(), "") is True


def test_unknown_trigger_type_returns_false() -> None:
    rule = _rule(trigger_type="history", normalized=["胃病"])
    assert _rule_triggered(
        rule, PatientProfile(conditions=["胃病"]), set(), ""
    ) is False


def test_unknown_trigger_type_is_reported_as_warning() -> None:
    rules = [
        _rule(
            rule_id="TB-Y",
            trigger_type="history",
            normalized=["胃病"],
            forbidden=["麻黄"],
        )
    ]

    findings = _check_taboo_rules(
        rules, ["麻黄"], {}, PatientProfile(conditions=["胃病"]), set(), ""
    )

    assert findings == [("warn", "TB-Y 的 trigger_type=history 未识别，已跳过")]
