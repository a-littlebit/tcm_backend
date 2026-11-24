"""一条完整临床路径走接口：录症状 → 追问 → 补证据 → 辨证 → 出方 → 结束。"""

import pytest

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
async def test_full_path(fake_deps, tmp_path) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}, {"name": "喜温喜按"}]),
        tool("diagnose"),
        say("还需要问几个问题"),
        tool("add_symptoms", items=[
            {"name": "口苦"}, {"name": "食欲不振"}, {"name": "大便溏薄"},
        ]),
        tool("diagnose"),
        tool("recommend_formulas"),
        tool("finish"),
        say("已出方"),
    ])
    container = make_container(fake_deps, tmp_path, llm)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers, "门诊 1 号")

        async with client.stream(
            "POST",
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "胃隐隐作痛，按着舒服"},
            headers=headers,
        ) as response:
            await parse_frames(response)

        view = (
            await client.get(f"/api/v1/sessions/{session_id}", headers=headers)
        ).json()
        assert view["stage"] == "awaiting_followup"
        assert view["followup"]["questions"]

        async with client.stream(
            "POST",
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "还口苦，吃不下，大便稀"},
            headers=headers,
        ) as response:
            await parse_frames(response)

        view = (
            await client.get(f"/api/v1/sessions/{session_id}", headers=headers)
        ).json()
        listed = (await client.get("/api/v1/sessions", headers=headers)).json()

    assert view["stage"] == "completed"
    assert view["formulas"]["primary"] == "半夏泻心汤"
    assert view["frozen"] is True
    assert view["busy"] is False
    assert [m["role"] for m in view["messages"]][0] == "user"

    # 列表能反映这一轮的进展
    assert listed["total"] == 1
    assert listed["sessions"][0]["stage"] == "completed"
    assert listed["sessions"][0]["evidence_count"] >= 5
    assert listed["sessions"][0]["last_message"] == "已出方"
    container.close()
