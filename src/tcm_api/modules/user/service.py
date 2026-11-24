"""医生改自己的资料。

只允许改显示名：用户名一改，已有日志与将来的病历都会断链，本轮不支持。
改密码不影响已签发的 token（没有黑名单），最长 ``jwt_ttl_hours`` 后自然失效。
"""

from __future__ import annotations

from tcm_api.container import Container
from tcm_api.errors import ApiError
from tcm_api.security import hash_password, verify_password


class UserService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def update_display_name(self, user_id: str, display_name: str) -> dict:
        self._container.db.update_display_name(user_id, display_name.strip())
        return self._container.db.get_user(user_id) or {}

    def change_password(self, user_id: str, old: str, new: str) -> None:
        record = self._container.db.get_user(user_id)
        if record is None:
            raise ApiError(401, "invalid_token", "登录凭据对应的账号不存在")

        stored = self._container.db.get_user_by_username_with_hash(record["username"])
        if not verify_password(old or "", (stored or {}).get("password_hash", "")):
            raise ApiError(401, "invalid_credentials", "原密码错误")

        floor = self._container.settings.min_password_len
        if len(new or "") < floor:
            raise ApiError(400, "weak_password", f"密码不能少于 {floor} 位")
        if new == old:
            raise ApiError(409, "password_unchanged", "新密码与原密码相同")

        self._container.db.update_password(user_id, hash_password(new))
