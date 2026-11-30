"""前端契约：``SessionView`` 与 SSE 事件。

面板不做推理，只按这两份契约渲染。字段名一旦改动，前端就会静默错位，所以
这里用集合断言锁住结构，而不是只检查「能序列化」。
"""

from __future__ import annotations

import asyncio
import json

import pytest

from test_agent_flow import FakeLLM, run_turn, say, tool

from tcm_agent import events
from tcm_agent.session import SessionStore
from tcm_inference.domain.evidence import Evidence

VIEW_KEYS = {
    "session_id", "stage", "version", "active_run", "frozen",
    "messages", "evidence", "other_mentions",
    "diagnosis", "followup", "formulas", "ancient", "selected_formula", "emr",
}


@pytest.fixture
def store(fake_deps):
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛", "raw": "胃隐隐作痛"}]),
        tool("record_other_mention", text="心里发慌"),
        tool("diagnose"),
        say("还需要问几个问题"),
    ])
    store = SessionStore(fake_deps, llm)
    asyncio.run(run_turn(store.create("s1"), "胃隐隐作痛"))
    yield store
    store.close()


def test_view_has_contract_keys(store) -> None:
    payload = store.snapshot_of("s1").model_dump()

    assert set(payload) == VIEW_KEYS
    assert payload["stage"] == "awaiting_followup"
    assert payload["frozen"] is False
    assert payload["version"] >= 1

    assert set(payload["evidence"][0]) == {
        "atom_id", "name", "source", "confidence", "raw", "status", "reason", "raw_payload_ref",
    }
    assert set(payload["diagnosis"]) == {
        "top", "candidates", "sufficiency", "confirmed_atoms",
        "missing", "evidence", "composite", "red_flags",
    }
    assert set(payload["formulas"]) == {
        "syndrome", "tier", "primary", "backup", "blocked", "can_prescribe", "warnings",
    }


def test_view_folds_tool_calls_into_messages(store) -> None:
    messages = store.snapshot_of("s1").messages

    assert [m.role for m in messages] == [
        "user", "assistant", "assistant", "assistant", "assistant",
    ]
    assert messages[0].content == "胃隐隐作痛"
    assert messages[1].tool_calls[0].name == "add_symptoms"
    assert messages[1].tool_calls[0].ok is True
    assert "录入" in messages[1].tool_calls[0].result
    assert messages[-1].content == "还需要问几个问题"


def test_view_reports_other_mentions(store) -> None:
    view = store.snapshot_of("s1")

    assert [m.text for m in view.other_mentions] == ["心里发慌"]
    assert {e.atom_id for e in view.evidence} == {"L1-S001"}


def test_view_keeps_removed_evidence_visible(store) -> None:
    store.graph.update_state(store.get("s1").config, {
        "inference": store.get("s1").values()["inference"].with_evidence(
            Evidence(atom_id="L1-S002", source="agent", confidence=1.0,
                     status="removed_by_agent")
        )
    })

    row = next(e for e in store.snapshot_of("s1").evidence if e.atom_id == "L1-S002")
    assert row.status == "removed_by_agent"
    assert row.confidence == 1.0


def test_view_followup_questions_carry_atom_ids(store) -> None:
    view = store.snapshot_of("s1")

    assert view.followup.round == 1
    assert view.followup.questions
    for question in view.followup.questions:
        assert set(question) == {"id", "text", "atom_ids"}
        assert question["text"]
        assert question["atom_ids"], "每个追问都应能指回具体原子"


def test_every_event_serialises_to_sse() -> None:
    frames = [
        events.turn_started(1),
        events.message_delta("你好"),
        events.tool_call("add_symptoms", '{"items": []}'),
        events.tool_result("add_symptoms", "录入 1 项", True),
        events.state_changed(3, "normalized"),
        events.error("session_frozen", "会话已结束"),
        events.done("msg-1"),
    ]

    for frame in frames:
        text = frame.to_sse()
        assert text.startswith(f"event: {frame.type}\n")
        assert text.endswith("\n\n")
        body = text.split("data: ", 1)[1].strip()
        assert isinstance(json.loads(body), dict)


def test_respond_emits_contract_event_types(fake_deps) -> None:
    llm = FakeLLM([tool("add_symptoms", items=[{"name": "口苦"}]), say("记下了")])
    other = SessionStore(fake_deps, llm)

    async def scenario() -> list:
        return [
            event.data | {"type": event.type}
            async for event in other.create("s2").respond("口苦")
        ]

    observed = asyncio.run(scenario())

    assert observed[0]["type"] == "turn_started"
    assert observed[-1]["type"] == "done"
    assert {"tool_call", "tool_result", "message_delta", "state_changed"} <= {
        e["type"] for e in observed
    }
    changed = next(e for e in observed if e["type"] == "state_changed")
    assert changed["stage"] == "normalized"
    other.close()
