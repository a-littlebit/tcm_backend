"""RunHub：一轮跑在后台，订阅者可以补发已发生的事件。"""

import asyncio

import pytest

from tcm_agent.events import Event, done
from tcm_api.modules.agent.runs import RunHub


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


def test_subscribe_replays_from_begin() -> None:
    hub = RunHub()
    seen: list[str] = []

    async def source():
        yield Event("turn_started", {"turn": 1})
        yield Event("tool_call", {"name": "add_symptoms", "args_summary": "{}"})
        await asyncio.sleep(0)
        yield done("m1")

    async def scenario() -> None:
        run = hub.start("s1", 1, source())
        async for event in hub.subscribe(run, from_begin=True):
            seen.append(event.type)

    asyncio.run(scenario())
    assert seen == ["turn_started", "tool_call", "done"]
    hub.close()


def test_subscribe_from_now_skips_backlog() -> None:
    hub = RunHub()
    seen: list[str] = []

    async def source():
        yield Event("turn_started", {"turn": 1})
        await asyncio.sleep(0.02)
        yield done("m1")

    async def scenario() -> None:
        run = hub.start("s1", 1, source())
        await asyncio.sleep(0.01)          # 让 turn_started 先进缓冲
        async for event in hub.subscribe(run, from_begin=False):
            seen.append(event.type)

    asyncio.run(scenario())
    assert seen == ["done"]
    hub.close()


def test_active_turns_none_after_finish_but_current_keeps_replay() -> None:
    hub = RunHub()

    async def source():
        yield done("m1")

    async def scenario() -> None:
        run = hub.start("s1", 1, source())
        await run.finished.wait()
        assert hub.active("s1") is None
        assert hub.current("s1") is run
        replayed = [e.type async for e in hub.subscribe(run, from_begin=True)]
        assert replayed == ["done"]

    asyncio.run(scenario())
    hub.close()


def test_error_in_source_is_converted_to_error_event() -> None:
    hub = RunHub()
    seen: list[str] = []

    async def source():
        yield Event("turn_started", {"turn": 1})
        raise RuntimeError("炸了")

    async def scenario() -> None:
        run = hub.start("s1", 1, source())
        async for event in hub.subscribe(run, from_begin=True):
            seen.append(event.type)

    asyncio.run(scenario())
    assert seen == ["turn_started", "error", "done"]
    hub.close()


def test_two_subscribers_share_one_run() -> None:
    hub = RunHub()
    first: list[str] = []
    second: list[str] = []

    async def source():
        yield Event("turn_started", {"turn": 1})
        await asyncio.sleep(0.01)
        yield done("m1")

    async def scenario() -> None:
        run = hub.start("s1", 1, source())

        async def watch(sink: list[str], from_begin: bool) -> None:
            async for event in hub.subscribe(run, from_begin=from_begin):
                sink.append(event.type)

        await asyncio.gather(watch(first, True), watch(second, True))

    asyncio.run(scenario())
    assert first == second == ["turn_started", "done"]
    hub.close()


def test_retire_removes_finished_run() -> None:
    hub = RunHub(ttl_seconds=0)
    seen: list[str] = []

    async def source():
        yield done("m1")

    async def scenario() -> None:
        run = hub.start("s1", 1, source())
        async for event in hub.subscribe(run, from_begin=True):
            seen.append(event.type)
        for _ in range(20):          # 等 call_later(0) 的回收
            await asyncio.sleep(0.01)
            if hub.current("s1") is None:
                break
        assert hub.current("s1") is None

    asyncio.run(scenario())
    assert seen == ["done"]
    hub.close()
