"""SSE 事件：前端与 Agent 之间的唯一推送契约。

断线不续传：前端重连后拉一次 ``GET /sessions/{id}`` 的快照继续渲染。因为
``state_changed`` 只带版本号与阶段，真正的数据永远从快照取，事件流丢了也不会
让面板停在错误的中间状态。
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Literal

EventType = Literal[
    "turn_started",
    "message_delta",
    "tool_call",
    "tool_result",
    "state_changed",
    "error",
    "done",
]


@dataclass(frozen=True)
class Event:
    type: EventType
    data: dict = field(default_factory=dict)

    def to_sse(self) -> str:
        payload = json.dumps(self.data, ensure_ascii=False)
        return f"event: {self.type}\ndata: {payload}\n\n"


def turn_started(turn: int) -> Event:
    return Event("turn_started", {"turn": turn})


def message_delta(text: str) -> Event:
    return Event("message_delta", {"text": text})


def tool_call(name: str, args_summary: str) -> Event:
    return Event("tool_call", {"name": name, "args_summary": args_summary})


def tool_result(name: str, summary: str, ok: bool) -> Event:
    return Event("tool_result", {"name": name, "summary": summary, "ok": ok})


def state_changed(version: int, stage: str) -> Event:
    return Event("state_changed", {"version": version, "stage": stage})


def error(code: str, message: str) -> Event:
    return Event("error", {"code": code, "message": message})


def done(message_id: str = "") -> Event:
    return Event("done", {"message_id": message_id})
