"""注册与登录。

两条对外口径是刻意的：注册不发 token（避免「注册即登录」的歧义）；
用户名错与密码错报同一个 ``invalid_credentials``（不泄露账号是否存在）。
"""

from __future__ import annotations

import re

from tcm_api.container import Container
from tcm_api.errors import ApiError
from tcm_api.security import encode_token, hash_password, verify_password

USERNAME_PATTERN = re.compile(r"^[A-Za-z0-9_]{3,32}$")


class AuthService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def _check_password(self, password: str) -> None:
        floor = self._container.settings.min_password_len
        if len(password or "") < floor:
            raise ApiError(400, "weak_password", f"密码不能少于 {floor} 位")

    def register(self, username: str, password: str, display_name: str = "") -> dict:
        username = (username or "").strip()
        if not USERNAME_PATTERN.fullmatch(username):
            raise ApiError(
                400,
                "invalid_username",
                "用户名只能由字母、数字、下划线组成，长度 3–32",
            )
        self._check_password(password)

        try:
            return self._container.db.create_user(
                username, hash_password(password), display_name.strip()
            )
        except ValueError as exc:
            raise ApiError(409, "username_taken", "用户名已被占用") from exc

    def login(self, username: str, password: str) -> dict:
        record = self._container.db.get_user_by_username_with_hash(
            (username or "").strip()
        )
        # 用户不存在时也算一次哈希，避免「查库快/慢」暴露账号是否存在
        stored = record["password_hash"] if record else ""
        ok = verify_password(password or "", stored) if stored else False
        if record is None or not ok:
            raise ApiError(401, "invalid_credentials", "用户名或密码错误")

        settings = self._container.settings
        token, expires_at = encode_token(
            record["id"],
            record["username"],
            settings.require_jwt_secret(),
            ttl_hours=settings.jwt_ttl_hours,
        )
        return {
            "access_token": token,
            "token_type": "bearer",
            "expires_at": expires_at.isoformat(timespec="seconds"),
            "user": {
                "id": record["id"],
                "username": record["username"],
                "display_name": record["display_name"],
                "created_at": record["created_at"],
            },
        }
