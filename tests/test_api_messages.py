"""对话链路：建本轮 → 订阅 → 事件序列；以及附挂与无轮即完成。"""

import asyncio

import pytest

from tcm_agent.events import Event, done
from tcm_api.app import create_app

from api_support import (
    make_client,
    make_container,
    new_session,
    parse_frames,
    sign_in,
)
from test_agent_flow import FakeLLM, say, tool


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_message_streams_full_event_sequence(fake_deps, tmp_path) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}]),
        tool("diagnose"),
        say("记下了"),
    ])
    container = make_container(fake_deps, tmp_path, llm)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)

        async with client.stream(
            "POST",
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "胃隐隐作痛"},
            headers=headers,
        ) as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            frames = await parse_frames(response)

        view = (
            await client.get(f"/api/v1/sessions/{session_id}", headers=headers)
        ).json()

    names = [name for name, _ in frames]
    assert names[0] == "run_started"
    assert "turn_started" in names
    assert names.count("tool_call") == 2
    assert names.count("tool_result") == 2
    assert "state_changed" in names
    assert "message_delta" in names
    assert names[-1] == "done"
    assert [m["role"] for m in view["messages"]][0] == "user"
    assert view["busy"] is False
    container.close()


@pytest.mark.anyio
async def test_stream_without_active_run_returns_done(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        async with client.stream(
            "GET", f"/api/v1/sessions/{session_id}/stream", headers=headers
        ) as response:
            assert response.status_code == 200
            frames = await parse_frames(response)

    assert [name for name, _ in frames] == ["done"]
    container.close()


@pytest.mark.anyio
async def test_stream_replays_buffered_events(fake_deps, tmp_path) -> None:
    """换一个「慢」的轮：GET 附挂时能看到已经发生的事件。"""
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async def slow_source():
        yield Event("turn_started", {"turn": 1})
        await asyncio.sleep(0.05)
        yield done("m1")

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        run = container.hub.start(session_id, 1, slow_source())
        async with client.stream(
            "GET",
            f"/api/v1/sessions/{session_id}/stream?from=begin",
            headers=headers,
        ) as response:
            frames = await parse_frames(response)

    assert [name for name, _ in frames] == ["turn_started", "done"]
    assert run.finished.is_set()
    container.close()


@pytest.mark.anyio
async def test_message_rejected_while_busy(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async def slow_source():
        yield Event("turn_started", {"turn": 1})
        await asyncio.sleep(0.2)

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        container.hub.start(session_id, 1, slow_source())
        response = await client.post(
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "再来一句"},
            headers=headers,
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_busy"
    container.close()


@pytest.mark.anyio
async def test_message_requires_llm(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "胃痛"},
            headers=headers,
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "llm_unavailable"
    container.close()


@pytest.mark.anyio
async def test_empty_text_rejected(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path, FakeLLM([]))
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        response = await client.post(
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "   "},
            headers=headers,
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "empty_text"
    container.close()
