"""红旗中断后，新回合必须在入口被拒绝，而不是让 LLM 继续撞工具门。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from langchain_core.messages import AIMessage

from tcm_agent.session import SessionStore
from tcm_api.errors import ApiError
from tcm_api.modules.agent.service import AgentService
from tcm_inference.domain.state import Stage
from tcm_inference.safety import RedFlag
from tcm_inference.steps import redflag


class FakeLLM:
    def __init__(self, script):
        self.script = list(script)

    def bind_tools(self, specs):
        return self

    def invoke(self, messages):
        if not self.script:
            return AIMessage(content="（脚本结束）")
        step = self.script.pop(0)
        if step[0] == "say":
            return AIMessage(content=step[1])
        _, name, args = step
        return AIMessage(content="", tool_calls=[{
            "name": name, "args": args, "id": "c1"
        }])


def _halted_session(fake_deps):
    """用真实红旗步骤把会话打到 HALTED。"""
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(
        redflag,
        "check_red_flags",
        lambda text, repo, profile=None: [
            RedFlag(rule_id="RF-01", text="消化道出血征象", action="急诊", hits=("发黑",))
        ] if "发黑" in text else [],
    )
    try:
        llm = FakeLLM([
            ("tool", "add_symptoms", {"items": [{"name": "胃脘隐痛", "raw": "大便发黑"}]}),
            ("say", "请尽快就医"),
        ])
        store = SessionStore(fake_deps, llm)
        session = store.create("s1")
        events = asyncio.run(_collect(session.respond("大便发黑")))
        assert session.values()["inference"].stage == Stage.HALTED
        assert events
        return store, session
    finally:
        monkeypatch.undo()


async def _collect(aiter):
    return [event async for event in aiter]


def test_frozen_session_rejects_new_turn(fake_deps):
    _store, session = _halted_session(fake_deps)

    events = asyncio.run(_collect(session.respond("还能继续问吗")))

    assert any(e.type == "error" and e.data.get("code") == "session_frozen" for e in events)
    assert not any(e.type == "turn_started" for e in events)


def test_start_run_rejects_frozen_session(fake_deps):
    store, session = _halted_session(fake_deps)
    container = SimpleNamespace(
        db=SimpleNamespace(
            get_session=lambda sid: {"id": sid, "owner_id": "d1", "patient_id": None},
            touch_session=lambda sid: None,
        ),
        store=store,
        hub=SimpleNamespace(active=lambda sid: None),
        llm=object(),
        llm_config=SimpleNamespace(available=lambda uid: True),
        settings=SimpleNamespace(max_text_chars=4000),
    )
    service = AgentService(container)
    from tcm_api.deps import Doctor

    with pytest.raises(ApiError) as exc:
        service.start_run("s1", "还能继续问吗", Doctor(id="d1", name="医生"))
    assert exc.value.code == "session_frozen"
