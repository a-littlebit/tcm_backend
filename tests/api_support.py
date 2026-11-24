"""API 测试共用：建容器、建客户端、登录、建会话、解析 SSE 帧。"""

from __future__ import annotations

import json

from httpx import ASGITransport, AsyncClient

from tcm_api.app import create_app
from tcm_api.container import Container

# 测试统一密钥：不读环境，长度满足 PyJWT 的 32 字节建议值。
TEST_SECRET = "test-secret-at-least-32-characters-long"
TEST_PASSWORD = "pass12345"


def make_container(
    fake_deps, tmp_path, llm=None, *, jwt_secret: str = TEST_SECRET
) -> Container:
    return Container.build_for_tests(
        repo=fake_deps.repo, llm=llm, data_dir=tmp_path, jwt_secret=jwt_secret
    )


def make_app(container: Container):
    return create_app(container=container)


def make_client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


def auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def sign_in(client, username: str = "doctor_li") -> dict:
    """注册（已存在则忽略）并登录，返回 Authorization 头。"""
    await client.post("/api/v1/auth/register", json={
        "username": username, "password": TEST_PASSWORD, "display_name": username,
    })
    response = await client.post("/api/v1/auth/login", json={
        "username": username, "password": TEST_PASSWORD,
    })
    return auth_headers(response.json()["access_token"])


async def new_session(client, headers: dict, title: str = "",
                      patient_id: str | None = None) -> str:
    payload: dict = {"title": title}
    if patient_id is not None:
        payload["patient_id"] = patient_id
    response = await client.post("/api/v1/sessions", json=payload, headers=headers)
    return response.json()["session_id"]


async def parse_frames(response) -> list[tuple[str, dict]]:
    """把 SSE 响应读成 [(event, data), ...]。"""
    events: list[tuple[str, dict]] = []
    name = ""
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line[len("event: "):]
        elif line.startswith("data: "):
            events.append((name, json.loads(line[len("data: "):])))
    return events
