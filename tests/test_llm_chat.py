"""聊天适配层：重试与失败语义（不联网）。"""

from __future__ import annotations

import pytest

from tcm_inference.config import Settings
from tcm_inference.llm.atoms import AtomSelection
from tcm_inference.llm.chat import LLMUnavailable, _OpenAIChat, build_chat


class _Message:
    usage_metadata = {"input_tokens": 10, "output_tokens": 5, "total_tokens": 15}


class _Structured:
    def __init__(self, outcomes: list[object]) -> None:
        self.outcomes = outcomes
        self.calls = 0

    def invoke(self, messages):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _LLM:
    def __init__(self, outcomes: list[object]) -> None:
        self.structured = _Structured(outcomes)
        self.include_raw: bool | None = None

    def with_structured_output(self, schema, include_raw: bool = False):
        self.include_raw = include_raw
        return self.structured


def test_structured_chat_retries_once_then_succeeds() -> None:
    parsed = AtomSelection(atoms=[])
    llm = _LLM([
        RuntimeError("transient"),
        {"raw": _Message(), "parsed": parsed, "parsing_error": None},
    ])
    chat = _OpenAIChat(llm)

    out = chat.invoke(AtomSelection, "system", "user")

    assert out is parsed
    assert llm.structured.calls == 2
    assert llm.include_raw is True
    assert chat.last_usage["total_tokens"] == 15


def test_structured_chat_raises_after_one_retry() -> None:
    llm = _LLM([RuntimeError("a"), RuntimeError("b")])
    chat = _OpenAIChat(llm)

    with pytest.raises(LLMUnavailable):
        chat.invoke(AtomSelection, "system", "user")

    assert llm.structured.calls == 2


def test_build_chat_without_api_key_raises(monkeypatch) -> None:
    monkeypatch.delenv("TCM_TEST_LLM_KEY", raising=False)

    with pytest.raises(LLMUnavailable):
        build_chat(Settings(llm_api_key_env="TCM_TEST_LLM_KEY"))
