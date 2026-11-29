"""患者档案每轮注入状态，红旗能看到年龄。"""

from __future__ import annotations

from tcm_inference.domain.profile import PatientProfile


def test_payload_carries_profile(monkeypatch) -> None:
    from tcm_agent import session as session_mod

    def fake_graph():
        class G:
            def get_state(self, config):
                class S:
                    values = {"messages": []}
                return S()
        return G()

    s = session_mod.Session("s1", store=None, deps=None, lock=None)  # type: ignore[arg-type]
    monkeypatch.setattr(s, "_graph", fake_graph)

    payload = s._payload("您好", profile=PatientProfile(age=41, conditions=["高血压"]))

    assert payload["profile"].age == 41
    assert payload["messages"][0].content == "您好"


class _RedFlagRepo:
    def meta(self, key: str) -> dict:
        if key == "syndromes":
            return {"syndromes": [], "groups": {}, "red_flags": [{
                "id": "RF-06",
                "text": "年龄 > 40 岁的上腹不适需排查器质性疾病",
                "action": "提示",
                "keywords": [],
                "interrupt": False,
            }]}
        raise KeyError(key)


def test_age_profile_fires_red_flag_without_text() -> None:
    """只看档案的规则（RF-06 年龄）没有对话文本也必须能命中。"""
    from tcm_inference.domain.state import InferenceState
    from tcm_inference.steps import redflag
    from tcm_inference.steps.base import Deps

    state = InferenceState.new("s").model_copy(
        update={"profile": PatientProfile(age=61)}
    )

    after = redflag.run(state, Deps(repo=_RedFlagRepo()), state.profile)

    assert [hit.rule_id for hit in after.red_flags] == ["RF-06"]
