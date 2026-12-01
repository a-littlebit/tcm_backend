"""OpenAI 兼容端点的聊天适配与结构化输出协议。

设计约束
--------
- **不在模块导入期读环境变量**：``build_chat`` 被调用时才查 ``api_key_env``，
  这样测试与 CLI 可以先 import、后配置。
- 真实实现用 ``with_structured_output(schema)``，让模型按 pydantic schema 返回；
  失败重试 1 次（共 2 次调用），仍失败抛 :class:`LLMUnavailable`，由上层降级。
- ``max_retries=0``：把重试权收回本模块，避免 SDK 隐式重试悄悄消耗额度。
"""

from __future__ import annotations

import os
from typing import Protocol, TypeVar

from pydantic import BaseModel

from ..config import Settings

T = TypeVar("T", bound=BaseModel)


class LLMUnavailable(RuntimeError):
    """LLM 未配置或调用失败。调用方应回退到规则/跳过路径。"""


class StructuredChat(Protocol):
    """一次「按 schema 取结构」的最小接口，测试用 Fake 即可替换。"""

    def invoke(self, schema: type[T], system: str, user: str) -> T:
        ...


class _OpenAIChat:
    """``langchain_openai.ChatOpenAI`` 的薄封装，负责重试与用量记录。"""

    def __init__(self, llm: object) -> None:
        self._llm = llm
        self.last_usage: dict[str, int] = {}
        self.total_usage: dict[str, int] = {}

    def _record_usage(self, usage: dict | None) -> None:
        if not isinstance(usage, dict):
            return
        current = {
            key: int(usage.get(key, 0) or 0)
            for key in ("input_tokens", "output_tokens", "total_tokens")
        }
        self.last_usage = current
        for key, value in current.items():
            self.total_usage[key] = self.total_usage.get(key, 0) + value

    def invoke(self, schema: type[T], system: str, user: str) -> T:
        structured = self._llm.with_structured_output(schema, include_raw=True)
        messages = [("system", system), ("human", user)]
        last_exc: Exception | None = None

        for _ in range(2):  # 首次 + 重试 1 次
            try:
                raw = structured.invoke(messages)
                if isinstance(raw, dict):
                    message = raw.get("raw")
                    parsed = raw.get("parsed")
                    error = raw.get("parsing_error")
                else:  # 某些实现忽略 include_raw，直接返回模型
                    message, parsed, error = None, raw, None
                if message is not None:
                    self._record_usage(getattr(message, "usage_metadata", None))
                if error is not None:
                    raise error
                if not isinstance(parsed, schema):
                    raise ValueError("结构化输出不是期望的 schema")
                return parsed
            except Exception as exc:  # 网络、超时、schema 解析失败
                last_exc = exc

        raise LLMUnavailable(
            f"LLM 调用失败（已重试 1 次）：{type(last_exc).__name__}: {last_exc}"
        ) from last_exc


def chat_kwargs(settings: Settings) -> dict:
    """``ChatOpenAI`` 的构造参数（不含 api_key），便于单测断言。

    默认带 ``extra_body={"enable_thinking": False}``：思考模式在 2C2G 上会把
    completion token 放大到不可接受（实测一次原子识别 1848 token），且结构化
    输出不需要推理过程。需要思考时显式设 ``TCM_LLM_DISABLE_THINKING=false``。
    """
    kwargs: dict = {
        "model": settings.llm_model,
        "temperature": 0,
        "max_retries": 0,
        "timeout": 60,
    }
    if settings.llm_disable_thinking:
        kwargs["extra_body"] = {"enable_thinking": False}
    base_url = settings.llm_base_url.strip()
    if base_url:
        kwargs["base_url"] = base_url
    return kwargs


def build_chat_model(settings: Settings) -> object:
    """构造裸 ``ChatOpenAI``，供需要工具调用（``bind_tools``）的调用方使用。

    :func:`build_chat` 把它包成 ``StructuredChat``；Agent 层需要工具调用能力，
    直接拿裸模型。两条路径共用同一套 ``chat_kwargs``，避免参数各写一份。

    ``base_url`` 必填：留空时 ``ChatOpenAI`` 会静默连 ``api.openai.com``，拿着
    别家的 key 打过去表现为长时间无响应，最后才超时——不如在这里直接说清楚。
    用官方端点就把 ``TCM_LLM_BASE_URL`` 显式写成 ``https://api.openai.com/v1``。
    """
    api_key = os.getenv(settings.llm_api_key_env, "").strip()
    if not api_key:
        raise LLMUnavailable(f"未设置环境变量 {settings.llm_api_key_env}")
    if not settings.llm_base_url.strip():
        raise LLMUnavailable(
            "未设置 TCM_LLM_BASE_URL：需要一个 OpenAI 兼容端点地址，"
            "官方端点请显式填写 https://api.openai.com/v1"
        )

    from langchain_openai import ChatOpenAI

    kwargs = chat_kwargs(settings)
    kwargs["api_key"] = api_key
    return ChatOpenAI(**kwargs)


def build_chat(settings: Settings) -> StructuredChat:
    """按 Settings 构造真实客户端；缺 key 时立刻抛 :class:`LLMUnavailable`。"""
    return _OpenAIChat(build_chat_model(settings))
