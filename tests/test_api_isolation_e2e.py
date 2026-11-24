"""两名医生同时用：各自的会话、各自的对话，互相不可见。"""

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
async def test_two_doctors_are_isolated(fake_deps, tmp_path) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}]), say("记下了"),
        tool("add_symptoms", items=[{"name": "口苦"}]), say("记下了"),
    ])
    container = make_container(fake_deps, tmp_path, llm)
    app = create_app(container=container)

    async with make_client(app) as client:
        alice = await sign_in(client, "doctor_alice")
        bob = await sign_in(client, "doctor_bob")
        a_sid = await new_session(client, alice, "A 的门诊")
        b_sid = await new_session(client, bob, "B 的门诊")

        async with client.stream(
            "POST",
            f"/api/v1/sessions/{a_sid}/messages",
            json={"text": "胃隐隐作痛"},
            headers=alice,
        ) as response:
            await parse_frames(response)

        a_view = (await client.get(f"/api/v1/sessions/{a_sid}", headers=alice)).json()
        b_view = (await client.get(f"/api/v1/sessions/{b_sid}", headers=bob)).json()
        cross = await client.get(f"/api/v1/sessions/{a_sid}", headers=bob)

        a_list = (await client.get("/api/v1/sessions", headers=alice)).json()
        b_list = (await client.get("/api/v1/sessions", headers=bob)).json()

    assert [e["atom_id"] for e in a_view["evidence"]] == ["L1-S001"]
    assert b_view["evidence"] == []
    assert cross.status_code == 404
    assert a_list["total"] == 1 and b_list["total"] == 1
    assert a_list["sessions"][0]["session_id"] == a_sid
    assert b_list["sessions"][0]["session_id"] == b_sid
    container.close()


@pytest.mark.anyio
async def test_changing_password_does_not_break_existing_token(
    fake_deps, tmp_path
) -> None:
    """文档里写明：改密码不影响已签发 token，最长 12 小时后自然失效。"""
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        await client.post(
            "/api/v1/me/password",
            json={"old_password": "pass12345", "new_password": "newpass12345"},
            headers=headers,
        )
        # 老 token 仍然能用（契约如此，不是 bug）
        me = await client.get("/api/v1/auth/me", headers=headers)
        # 但旧密码登录不了了
        old_login = await client.post("/api/v1/auth/login", json={
            "username": "doctor_li", "password": "pass12345",
        })

    assert me.status_code == 200
    assert old_login.status_code == 401
    container.close()
