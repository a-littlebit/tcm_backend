"""FastAPI 依赖与鉴权。

``current_doctor`` 是唯一的身份入口：解 Bearer → 校验 JWT → 查 user 表。
换认证方案（如接 SSO）只改这个文件，路由签名不动。
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Request

from .container import Container
from .errors import ApiError
from .security import decode_token


@dataclass(frozen=True)
class Doctor:
    id: str
    name: str
    username: str = ""


def get_container(request: Request) -> Container:
    return request.app.state.container


def _bearer(request: Request) -> str:
    header = request.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise ApiError(401, "missing_bearer", "缺少 Authorization: Bearer <token>")
    return token.strip()


def current_doctor(
    request: Request, container: Container = Depends(get_container)
) -> Doctor:
    """解析 Bearer token 并查库。

    用户不存在时也报 ``invalid_token``：token 合法但账号已消失，对外不该区分
    「签名错了」和「这个人没了」。
    """
    claims = decode_token(_bearer(request), container.settings.require_jwt_secret())
    user = container.db.get_user(str(claims["sub"]))
    if user is None:
        raise ApiError(401, "invalid_token", "登录凭据对应的账号不存在")
    return Doctor(
        id=user["id"],
        name=user["display_name"] or user["username"],
        username=user["username"],
    )
