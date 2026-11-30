"""走接口跑完整路径，确认 generate_emr 写入的病历真的进了快照。"""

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
async def test_emr_generated_before_finish(fake_deps, tmp_path) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}, {"name": "喜温喜按"}]),
        tool("diagnose"),
        tool("add_symptoms", items=[
            {"name": "口苦"}, {"name": "食欲不振"}, {"name": "大便溏薄"},
        ]),
        tool("diagnose"),
        tool("recommend_formulas"),
        say("已出方，请在方剂面板选方"),
        # 选方后再生成病历
        tool("generate_emr"),
        tool("finish"),
        say("病历已生成"),
    ])
    container = make_container(fake_deps, tmp_path, llm)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        async with client.stream(
            "POST", f"/api/v1/sessions/{sid}/messages",
            json={"text": "胃隐隐作痛，按着舒服"}, headers=headers,
        ) as response:
            frames = await parse_frames(response)
        # 医生在方剂面板选方（与前端调用同一个 PATCH）
        selection = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": "半夏泻心汤"}, headers=headers,
        )
        assert selection.status_code == 200
        async with client.stream(
            "POST", f"/api/v1/sessions/{sid}/messages",
            json={"text": "生成病历"}, headers=headers,
        ) as response:
            frames.extend(await parse_frames(response))
        view = (await client.get(f"/api/v1/sessions/{sid}", headers=headers)).json()

    names = [name for name, _ in frames]
    assert "tool_call" in names
    assert view["stage"] == "completed"
    assert view["emr"] is not None
    assert "半夏泻心汤" in view["emr"]["prescription"]
    assert view["emr"]["generated_at"]
    container.close()
