"""CLI：参数解析、bootstrap 前置校验与聊天参数构造（不联网）。"""

from __future__ import annotations

import json

import pytest

from tcm_inference import cli
from tcm_inference.config import Settings
from tcm_inference.llm.chat import build_chat, chat_kwargs, LLMUnavailable


def test_bootstrap_help_exits_zero(capsys) -> None:
    with pytest.raises(SystemExit) as excinfo:
        cli.main(["bootstrap", "--help"])
    assert excinfo.value.code == 0
    out = capsys.readouterr().out
    assert "构建向量" in out


def test_version_prints_schema(tmp_path, monkeypatch, capsys) -> None:
    (tmp_path / "manifest.json").write_text(
        json.dumps({"bundle_version": "2026.11.23.1"}), encoding="utf-8"
    )
    monkeypatch.setenv("TCM_BUNDLE_DIR", str(tmp_path))

    assert cli.main(["version"]) == 0

    out = capsys.readouterr().out
    assert "state_schema=state.v2" in out
    assert "bundle_version=2026.11.23.1" in out
    assert "embed_model=" in out


def test_chat_kwargs_disable_thinking_by_default() -> None:
    assert chat_kwargs(Settings())["extra_body"] == {"enable_thinking": False}


def test_chat_kwargs_keep_thinking_when_disabled_flag_off() -> None:
    kwargs = chat_kwargs(Settings(llm_disable_thinking=False))
    assert "extra_body" not in kwargs


def test_build_chat_passes_extra_body(monkeypatch) -> None:
    monkeypatch.setenv("TCM_TEST_LLM_KEY", "test-key")
    captured: dict = {}

    class FakeChatOpenAI:
        def __init__(self, **kwargs) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("langchain_openai.ChatOpenAI", FakeChatOpenAI)

    build_chat(
        Settings(
            llm_api_key_env="TCM_TEST_LLM_KEY",
            llm_base_url="https://example.com/v1",
        )
    )

    assert captured["extra_body"] == {"enable_thinking": False}
    assert captured["api_key"] == "test-key"
    assert captured["base_url"] == "https://example.com/v1"


def test_build_chat_requires_base_url(monkeypatch) -> None:
    """base_url 留空会静默连 api.openai.com 然后超时，这里要直接拒绝。"""
    monkeypatch.setenv("TCM_TEST_LLM_KEY", "test-key")

    with pytest.raises(LLMUnavailable):
        build_chat(Settings(llm_api_key_env="TCM_TEST_LLM_KEY", llm_base_url=""))


def test_bootstrap_missing_bundle_exits_nonzero(tmp_path, monkeypatch, capsys) -> None:
    missing = tmp_path / "no-bundle"
    monkeypatch.setattr(cli, "Settings", lambda: Settings(bundle_dir=str(missing)))

    code = cli.main(["bootstrap"])

    assert code != 0
    err = capsys.readouterr().err
    assert "etl/export_bundle.py" in err


def test_bootstrap_invalid_bundle_exits_nonzero(tmp_path, monkeypatch, capsys) -> None:
    (tmp_path / "manifest.json").write_text(
        json.dumps({"schema_version": "tcm_bundle.v9", "bundle_version": "x"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(cli, "Settings", lambda: Settings(bundle_dir=str(tmp_path)))

    code = cli.main(["bootstrap"])

    assert code != 0
    assert "发布包校验失败" in capsys.readouterr().err
