"""用户自定义大模型：配置接口、模型解析、按用户路由。

这里锁的是「谁的 key、用在哪一轮」这层语义，不验证真实端点连通性——
构造模型不发网络请求，测试因此可以离线跑。
"""

from __future__ import annotations

import asyncio

import pytest
from langchain_core.messages import AIMessage

from tcm_agent.session import SessionStore
from tcm_api.llm_config import LLMConfigService, build_openai_model, _mask
from tcm_inference.llm.chat import LLMUnavailable

from api_support import make_client, make_container, new_session, sign_in


class _CountingLLM:
    """最小假模型：只数「谁被调用了」，不关心回答内容。"""

    def __init__(self) -> None:
        self.calls = 0

    def bind_tools(self, specs):
        return self

    def invoke(self, messages):
        self.calls += 1
        return AIMessage(content="收到")


# ---- HTTP 接口 ----


@pytest.mark.anyio
async def test_status_defaults_to_unconfigured(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = make_container_app(container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.get("/api/v1/me/llm-config", headers=headers)

    body = response.json()
    assert response.status_code == 200
    assert body["configured"] is False
    assert body["source"] == "none"
    assert body["api_key_set"] is False
    container.close()


@pytest.mark.anyio
async def test_save_returns_masked_key(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = make_container_app(container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        saved = await client.put(
            "/api/v1/me/llm-config",
            json={
                "base_url": "https://api.example.com/v1/",
                "model": "my-model",
                "api_key": "sk-1234567890abcdef",
            },
            headers=headers,
        )
        fetched = await client.get("/api/v1/me/llm-config", headers=headers)

    body = saved.json()
    assert saved.status_code == 200
    assert body["configured"] is True
    assert body["source"] == "custom"
    assert body["model"] == "my-model"
    assert body["base_url"] == "https://api.example.com/v1"  # 去掉尾部斜杠
    assert body["api_key_set"] is True
    assert body["api_key_hint"] == "sk-…cdef"
    assert "api_key" not in body           # 明文永不外泄
    assert fetched.json() == body
    container.close()


@pytest.mark.anyio
async def test_invalid_base_url_rejected(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = make_container_app(container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.put(
            "/api/v1/me/llm-config",
            json={"base_url": "api.example.com", "model": "m", "api_key": "k"},
            headers=headers,
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"
    container.close()


@pytest.mark.anyio
async def test_delete_falls_back_to_env(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path, _CountingLLM())
    app = make_container_app(container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        await client.put(
            "/api/v1/me/llm-config",
            json={"base_url": "https://a/v1", "model": "m", "api_key": "k12345678"},
            headers=headers,
        )
        cleared = await client.delete("/api/v1/me/llm-config", headers=headers)

    body = cleared.json()
    assert body["configured"] is True
    assert body["source"] == "env"
    assert body["api_key_set"] is True
    container.close()


@pytest.mark.anyio
async def test_blank_key_keeps_previous(fake_deps, tmp_path) -> None:
    """改模型名时不必重输密钥：留空沿用原 Key。"""
    container = make_container(fake_deps, tmp_path)
    app = make_container_app(container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        await client.put(
            "/api/v1/me/llm-config",
            json={"base_url": "https://a/v1", "model": "m1", "api_key": "sk-abcdefgh"},
            headers=headers,
        )
        changed = await client.put(
            "/api/v1/me/llm-config",
            json={"base_url": "https://a/v1", "model": "m2", "api_key": ""},
            headers=headers,
        )

    body = changed.json()
    assert body["model"] == "m2"
    assert body["api_key_hint"] == "sk-…efgh"   # 还是原来那把
    container.close()


@pytest.mark.anyio
async def test_first_config_requires_key(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = make_container_app(container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        response = await client.put(
            "/api/v1/me/llm-config",
            json={"base_url": "https://a/v1", "model": "m", "api_key": ""},
            headers=headers,
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "api_key_required"
    container.close()


@pytest.mark.anyio
async def test_incomplete_config_rejected_before_stream(fake_deps, tmp_path) -> None:
    """缺 base_url 必须在开流前拒绝，而不是让前端「一直正在思考」到超时。"""
    container = make_container(fake_deps, tmp_path)
    app = make_container_app(container)

    async with make_client(app) as client:
        headers = await sign_in(client)
        session_id = await new_session(client, headers)
        user = container.db.get_user_by_username_with_hash("doctor_li")
        # 绕过 schema 直写，模拟历史数据 / 手工改库留下的半套配置
        container.db.save_llm_config(user["id"], "   ", "m", "sk-abcdefgh")

        response = await client.post(
            f"/api/v1/sessions/{session_id}/messages",
            json={"text": "胃痛"},
            headers=headers,
        )

    body = response.json()["error"]
    assert response.status_code == 503
    assert body["code"] == "llm_unavailable"
    assert "Base URL" in body["message"]
    container.close()


@pytest.mark.anyio
async def test_config_requires_auth(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = make_container_app(container)

    async with make_client(app) as client:
        response = await client.get("/api/v1/me/llm-config")

    assert response.status_code == 401
    container.close()


# ---- 模型解析 ----


def _service(tmp_path, env_llm=None, factory=None) -> tuple[LLMConfigService, str]:
    from tcm_api.db import AppDB

    db = AppDB(tmp_path / "app.db")
    db.migrate()
    user = db.create_user("u1", "hash", "医生")
    return LLMConfigService(db, env_llm, factory=factory), user["id"]


def test_model_for_raises_without_any_config(tmp_path) -> None:
    service, user_id = _service(tmp_path)
    with pytest.raises(LLMUnavailable):
        service.model_for(user_id)


def test_model_for_caches_and_invalidates(tmp_path) -> None:
    built: list[tuple[str, str, str]] = []

    def factory(base_url: str, model: str, api_key: str):
        built.append((base_url, model, api_key))
        return _CountingLLM()

    service, user_id = _service(tmp_path, factory=factory)
    service.save(user_id, "https://a/v1", "m1", "key-111111")

    first = service.model_for(user_id)
    second = service.model_for(user_id)
    assert first is second
    assert len(built) == 1           # 同一份配置只构造一次

    service.save(user_id, "https://a/v1", "m2", "key-111111")
    service.model_for(user_id)
    assert len(built) == 2           # 换模型必须重建，否则还连着旧端点


def test_custom_model_uses_user_endpoint(tmp_path) -> None:
    """真实工厂只构造不发请求：校验 base_url 与模型名确实落到了客户端。"""
    service, user_id = _service(tmp_path)
    service.save(user_id, "https://api.example.com/v1", "my-model", "sk-abcdef0123")

    model = service.model_for(user_id)
    assert model.model_name == "my-model"
    assert str(model.openai_api_base).rstrip("/") == "https://api.example.com/v1"


def test_env_model_is_used_when_no_custom_config(tmp_path) -> None:
    env_llm = _CountingLLM()
    service, user_id = _service(tmp_path, env_llm=env_llm)
    assert service.model_for(user_id) is env_llm


def test_incomplete_stored_config_fails_fast(tmp_path) -> None:
    """半套配置不能落成「默认 OpenAI 端点 + 别家 key」这种静默错误。"""
    service, user_id = _service(tmp_path)
    service._db.save_llm_config(user_id, "", "m", "key-123456")

    assert service.available(user_id) is False
    assert "Base URL" in (service.problem(user_id) or "")
    with pytest.raises(LLMUnavailable):
        service.model_for(user_id)


def test_build_model_rejects_empty_base_url() -> None:
    with pytest.raises(LLMUnavailable):
        build_openai_model("", "m", "key-123456")


def test_mask_keeps_head_and_tail() -> None:
    assert _mask("sk-1234567890abcdef") == "sk-…cdef"
    assert _mask("short") == "*****"
    assert _mask("") == ""


# ---- 按用户路由到不同模型 ----


def _collect(session, text: str, user_id: str = "") -> list[dict]:
    async def run() -> list[dict]:
        return [
            event.data | {"type": event.type}
            async for event in session.respond(text, user_id=user_id)
        ]

    return asyncio.run(run())


def test_turn_uses_model_of_that_user(fake_deps) -> None:
    default_llm = _CountingLLM()
    user_llm = _CountingLLM()
    store = SessionStore(
        fake_deps,
        default_llm,
        llm_for=lambda uid: user_llm if uid == "u2" else default_llm,
    )

    _collect(store.get("s1"), "你好", user_id="u2")

    assert user_llm.calls == 1
    assert default_llm.calls == 0


def test_missing_config_becomes_error_event(fake_deps) -> None:
    def resolver(uid):
        raise LLMUnavailable("未配置大模型 API：请在模型设置中填写")

    store = SessionStore(fake_deps, None, llm_for=resolver)

    events = _collect(store.get("s1"), "你好")

    errors = [e for e in events if e["type"] == "error"]
    assert errors and errors[0]["code"] == "llm_unavailable"
    assert "模型设置" in errors[0]["message"]


class _UnauthorizedLLM:
    """模拟 provider 的 401：Key 填错时不该显示成「内部错误」。"""

    def bind_tools(self, specs):
        return self

    def invoke(self, messages):
        exc = RuntimeError("Incorrect API key provided")
        exc.status_code = 401
        raise exc


def test_rejected_key_becomes_config_hint(fake_deps) -> None:
    store = SessionStore(fake_deps, _UnauthorizedLLM())

    events = _collect(store.get("s1"), "你好")

    errors = [e for e in events if e["type"] == "error"]
    assert errors and errors[0]["code"] == "llm_unavailable"
    assert "HTTP 401" in errors[0]["message"]


def make_container_app(container):
    from tcm_api.app import create_app

    return create_app(container=container)


# 让 import 期就能发现循环依赖
_ = build_openai_model
