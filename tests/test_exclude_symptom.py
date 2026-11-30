"""exclude_symptom：精确匹配、留痕、不参与辨证、翻供可覆盖。"""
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
        "items": [{"atom_id": "L1-S001", "raw": "没有胃胀"}],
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


def test_denied_is_overridden_by_add_symptoms(fake_deps):
    out = build_exclude(fake_deps).handler(_state(), ExcludeSymptomArgs(**{
        "items": [{"atom_id": "L1-S001", "raw": "没有胃胀"}],
        "reason": "患者否认",
    }))
    st = dict(_state(), inference=out.update["inference"])
    add = build_add(fake_deps).handler(st, AddSymptomsArgs(**{
        "items": [{"atom_id": "L1-S001", "raw": "其实有"}],
    }))
    ev = add.update["inference"].evidence["L1-S001"]
    assert ev.status == "active"
