"""denied 证据不参与辨证，且不改既有 active 语义。"""
from tcm_inference.domain.evidence import Evidence


def test_denied_is_not_active():
    ev = Evidence(atom_id="L1-S001", source="agent", confidence=1.0,
                  status="denied_by_agent", raw="没有胃胀", reason="患者否认")
    assert ev.active is False


def test_denied_carries_raw_and_reason():
    ev = Evidence(atom_id="L1-S001", source="agent", confidence=1.0,
                  status="denied_by_agent", raw="没有胃胀", reason="患者否认")
    assert ev.raw == "没有胃胀"
    assert ev.reason == "患者否认"


def test_reason_defaults_to_empty():
    ev = Evidence(atom_id="L1-S001", source="agent", confidence=1.0)
    assert ev.reason == ""
