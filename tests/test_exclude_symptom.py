"""exclude_symptom：精确匹配、留痕、不参与辨证、Agent 不可翻供。"""
import json

import pytest

from tcm_agent.tools.base import ToolError
from tcm_agent.tools.evidence import (
    AddSymptomsArgs,
    ExcludeSymptomArgs,
    build_add,
    build_exclude,
)
from tcm_inference.domain.state import InferenceState


def _state():
    return {"inference": InferenceState(session_id="t"), "turn": 1, "version": 0}


def test_exclude_writes_denied_with_reason(fake_deps):
    args = ExcludeSymptomArgs(**{
        "items": [{"name": "胃脘隐痛", "raw": "没有胃胀"}],
        "reason": "患者否认",
    })
    outcome = build_exclude(fake_deps).handler(_state(), args)
    assert outcome.ok
    ev = outcome.update["inference"].evidence["L1-S001"]
    assert ev.status == "denied_by_agent"
    assert ev.raw == "没有胃胀"
    assert ev.reason == "患者否认"
    assert ev.active is False


def test_exclude_rejects_unknown_name(fake_deps):
    args = ExcludeSymptomArgs(**{
        "items": [{"name": "瞎编的症状"}],
        "reason": "",
    })
    with pytest.raises(ToolError) as exc:
        build_exclude(fake_deps).handler(_state(), args)
    assert exc.value.code == "unknown_atom"


def test_denied_is_not_overridden_by_add_symptoms(fake_deps):
    """患者否认后，Agent 不能靠重新录入把它翻回 active；改判走医生面板。"""
    out = build_exclude(fake_deps).handler(_state(), ExcludeSymptomArgs(**{
        "items": [{"name": "胃脘隐痛", "raw": "没有胃胀"}],
        "reason": "患者否认",
    }))
    st = dict(_state(), inference=out.update["inference"])
    add = build_add(fake_deps).handler(st, AddSymptomsArgs(**{
        "items": [{"name": "胃脘隐痛", "raw": "其实有"}],
    }))
    ev = add.update["inference"].evidence["L1-S001"]
    assert ev.status == "denied_by_agent"
    assert json.loads(add.message)["data"]["denied"] == ["L1-S001"]


def test_denied_raw_is_still_scanned_by_red_flags():
    """否认项的原话是患者说出来的，红旗覆盖面宁宽勿窄（设计 §6）。"""
    from tcm_inference.domain.evidence import Evidence
    from tcm_inference.domain.state import InferenceState

    state = InferenceState(session_id="t", text="胃脘痞满")
    state = state.with_evidence(Evidence(
        atom_id="L1-S001", source="agent", status="denied_by_agent",
        confidence=1.0, raw="最近发烧了", reason="患者否认胃胀"))
    assert "最近发烧了" in state.red_flag_text()
