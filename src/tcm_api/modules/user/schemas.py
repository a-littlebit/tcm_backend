from __future__ import annotations

from pydantic import BaseModel, Field, field_validator


class ProfileUpdate(BaseModel):
    display_name: str


class PasswordChange(BaseModel):
    old_password: str
    new_password: str


class LlmConfigUpdate(BaseModel):
    """用户自定义 OpenAI 兼容端点。

    ``api_key`` 可留空：已经有自定义配置时表示「沿用原 Key」，避免为了改模型名
    再手输一遍密钥；第一次配置则必须有值，由服务层判定。
    """

    base_url: str = Field(min_length=1, max_length=500)
    model: str = Field(min_length=1, max_length=200)
    api_key: str = Field(default="", max_length=500)

    @field_validator("base_url", "model", "api_key")
    @classmethod
    def _strip(cls, value: str) -> str:
        return value.strip()

    @field_validator("base_url")
    @classmethod
    def _scheme(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("base_url 必须以 http:// 或 https:// 开头")
        return value.rstrip("/")
