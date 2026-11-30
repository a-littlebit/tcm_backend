"""同一会话的并发标志：共享一份，异常后必须复位。"""

from __future__ import annotations

import asyncio
import threading

from tcm_agent.session import SessionStore


class ExplodingLLM:
    def bind_tools(self, specs):
        return self

    def stream(self, messages):
        raise RuntimeError("boom")


def _collect(session):
    async def run():
        return [e async for e in session.respond("随便说点什么")]
    return asyncio.run(run())


def test_concurrent_session_lookup_shares_one_flag(fake_deps):
    store = SessionStore(fake_deps, ExplodingLLM())
    barrier = threading.Barrier(8)
    sessions: list = []

    def make():
        barrier.wait()
        sessions.append(store._session("s1"))

    threads = [threading.Thread(target=make) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert len(store._flags) == 1
    assert all(not s.busy for s in sessions)

    store._flags["s1"] = True
    assert all(s.busy for s in sessions), "所有 Session 必须看到同一个标志"

    store._flags["s1"] = False
    assert all(not s.busy for s in sessions)


def test_flag_released_after_graph_exception(fake_deps):
    store = SessionStore(fake_deps, ExplodingLLM())
    session = store.create("s1")

    events = _collect(session)

    assert any(e.type == "error" and e.data.get("code") == "internal_error" for e in events)
    assert session.busy is False, "异常后标志必须复位"

    # 标志复位后还能再起一轮（同样报错，但不应是 session_busy）
    events2 = _collect(session)
    assert not any(e.data.get("code") == "session_busy" for e in events2)
