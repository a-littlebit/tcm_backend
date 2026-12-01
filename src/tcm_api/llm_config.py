"""用户自定义大模型：按 owner 解析模型，读不到就回退到进程级默认。

为什么放在 API 层而不是 ``tcm_inference``：这是「谁的 key」这种身份问题，
推理层只该拿到一个已经能用的模型对象，不该知道用户与凭据的存在。

安全口径
--------
- ``api_key`` 落库是明文（SQLite 列），但**按 ``owner_id`` 隔离**：接口只能读写
  当前登录用户自己那一行，任何响应都只回掩码，不回明文。
- 部署在远程时数据库也在服务端，因此这里不假设「库只在本机」。
- 换 key / 清空配置都会让缓存失效，避免旧模型对象继续被会话使用。
"""

from __future__ import annotations

from typing import Any, Callable

from tcm_inference.llm.chat import LLMUnavailable

from .errors import ApiError

# 缓存上限：正常只会有一个用户一份配置，超过说明在反复改配置，直接清空即可。
_MAX_CACHE = 32


def _mask(api_key: str) -> str:
    """只露头尾，够用户确认「填的是哪把 key」，又不足以复原。"""
    key = (api_key or "").strip()
    if not key:
        return ""
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:3]}…{key[-4:]}"


def build_openai_model(base_url: str, model: str, api_key: str) -> Any:
    """按用户配置造一个 OpenAI 兼容客户端。

    ``base_url`` 必须是完整地址：留空时 ``ChatOpenAI`` 会默默退回
    ``api.openai.com``，拿着别家的 key 去连官方端点，表现为长时间无响应、
    最后才超时——比直接报错难排查得多，所以在构造处就拦住。

    不注入 ``enable_thinking``：那是给默认千问端点用的私有字段，第三方
    兼容端点未必认；自定义配置保留 provider 自己的默认行为。
    """
    from langchain_openai import ChatOpenAI

    base = (base_url or "").strip()
    if not base:
        raise LLMUnavailable("模型配置缺少 Base URL：请在「模型设置」里重新保存")
    kwargs: dict = {
        "model": model,
        "api_key": api_key,
        "temperature": 0,
        "max_retries": 0,
        "timeout": 60,
        "base_url": base,
    }
    return ChatOpenAI(**kwargs)


class LLMConfigService:
    """用户级模型配置的读写与解析。"""

    def __init__(
        self,
        db,
        env_llm: Any = None,
        *,
        env_model: str = "",
        env_base_url: str = "",
        factory: Callable[[str, str, str], Any] | None = None,
    ) -> None:
        self._db = db
        self._env_llm = env_llm
        self._env_model = env_model
        self._env_base_url = env_base_url
        self._factory = factory or build_openai_model
        self._cache: dict[tuple[str, str, str], Any] = {}

    # ---- 读 ----

    def status(self, owner_id: str) -> dict:
        """给前端看的配置状态：永远不含明文 key。"""
        row = self._db.get_llm_config(owner_id)
        if row is not None:
            return {
                "configured": True,
                "source": "custom",
                "base_url": row["base_url"],
                "model": row["model"],
                "api_key_set": True,
                "api_key_hint": _mask(row["api_key"]),
                "updated_at": row["updated_at"],
            }
        if self._env_llm is not None:
            return {
                "configured": True,
                "source": "env",
                "base_url": self._env_base_url,
                "model": self._env_model,
                "api_key_set": True,
                "api_key_hint": "",
                "updated_at": "",
            }
        return {
            "configured": False,
            "source": "none",
            "base_url": "",
            "model": "",
            "api_key_set": False,
            "api_key_hint": "",
            "updated_at": "",
        }

    def problem(self, owner_id: str) -> str | None:
        """这一轮能不能开跑；不能就返回给用户看的原因。

        放在开流之前判定：等到模型请求里才发现，用户看到的是「一直正在思考」
        然后超时，比直接提示去补配置难懂得多。
        """
        row = self._db.get_llm_config(owner_id)
        if row is None:
            if self._env_llm is None:
                return (
                    "未配置大模型 API：请在左下角「模型设置」中填写 "
                    "base_url、API Key 与模型 ID"
                )
            return None
        missing = [
            label
            for label, value in (
                ("Base URL", row["base_url"]),
                ("模型 ID", row["model"]),
                ("API Key", row["api_key"]),
            )
            if not (value or "").strip()
        ]
        if missing:
            return (
                f"模型配置缺少 {'、'.join(missing)}："
                "请在左下角「模型设置」里补全后重新保存"
            )
        return None

    def available(self, owner_id: str) -> bool:
        """有自定义配置，或进程级默认模型可用。"""
        return self.problem(owner_id) is None

    def model_for(self, owner_id: str | None) -> Any:
        """解析这一轮该用哪个模型。配置不完整就抛 :class:`LLMUnavailable`。"""
        problem = self.problem(owner_id or "")
        if problem is not None:
            raise LLMUnavailable(problem)

        row = self._db.get_llm_config(owner_id) if owner_id else None
        if row is None:
            return self._env_llm

        key = (row["base_url"], row["model"], row["api_key"])
        model = self._cache.get(key)
        if model is None:
            if len(self._cache) >= _MAX_CACHE:
                self._cache.clear()
            model = self._factory(row["base_url"], row["model"], row["api_key"])
            self._cache[key] = model
        return model

    # ---- 写 ----

    def save(self, owner_id: str, base_url: str, model: str, api_key: str) -> dict:
        """写入配置；``api_key`` 留空时沿用已保存的那把。"""
        existing = self._db.get_llm_config(owner_id)
        key = (api_key or "").strip() or (existing["api_key"] if existing else "")
        if not key:
            raise ApiError(422, "api_key_required", "首次配置必须填写 API Key")
        self._db.save_llm_config(
            owner_id, base_url.strip(), model.strip(), key
        )
        self._cache.clear()
        return self.status(owner_id)

    def clear(self, owner_id: str) -> dict:
        self._db.delete_llm_config(owner_id)
        self._cache.clear()
        return self.status(owner_id)
