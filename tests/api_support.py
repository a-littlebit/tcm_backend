"""API 测试共用：建容器、建客户端、解析 SSE 帧。"""

from __future__ import annotations

import json

from httpx import ASGITransport, AsyncClient

from tcm_api.app import create_app
from tcm_api.container import Container


def make_container(fake_deps, tmp_path, llm=None) -> Container:
    return Container.build_for_tests(repo=fake_deps.repo, llm=llm, data_dir=tmp_path)


def make_app(container: Container):
    return create_app(container=container)


def make_client(app) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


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
