"""密码哈希与 JWT 签发校验。

密码用标准库 ``hashlib.scrypt``：不引 bcrypt/argon2 依赖，参数写进哈希串本身，
将来调成本不用改表结构。JWT 用 PyJWT，只做 HS256。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from datetime import datetime, timedelta, timezone

import jwt as pyjwt

from .errors import ApiError

# scrypt 成本参数：N=2^14 在 2C2G 上单次约 40ms，够用且不会拖慢登录。
_SCRYPT_N = 1 << 14
_SCRYPT_R = 8
_SCRYPT_P = 1
_DKLEN = 32
_SALT_BYTES = 16

_ALGORITHM = "HS256"
_TOKEN_TYPE = "access"


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def hash_password(password: str) -> str:
    """``scrypt$n$r$p$salt_b64$hash_b64``；参数随串走，验证时按串里的参数算。"""
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        dklen=_DKLEN,
    )
    return f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${_b64(salt)}${_b64(digest)}"


def verify_password(password: str, stored: str) -> bool:
    """常数时间比较；任何格式问题都返回 False，不抛异常（别让登录路径因脏数据 500）。"""
    try:
        scheme, n, r, p, salt_b64, hash_b64 = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = _unb64(hash_b64)
        actual = hashlib.scrypt(
            password.encode("utf-8"),
            salt=_unb64(salt_b64),
            n=int(n),
            r=int(r),
            p=int(p),
            dklen=len(expected),
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual, expected)


def encode_token(
    user_id: str, username: str, secret: str, *, ttl_hours: int = 12
) -> tuple[str, datetime]:
    """签发 access token，返回 ``(token, 过期时刻)``。

    ``exp`` 由这里算，调用方不用重复计算；返回 datetime 是为了让
    ``/auth/login`` 直接告诉前端什么时候失效。
    """
    now = datetime.now(timezone.utc)
    expires_at = now + timedelta(hours=ttl_hours)
    payload = {
        "sub": user_id,
        "usr": username,
        "typ": _TOKEN_TYPE,
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
    }
    return pyjwt.encode(payload, secret, algorithm=_ALGORITHM), expires_at


def decode_token(token: str, secret: str) -> dict:
    """校验签名与有效期，返回 claims。

    过期与非法**分开报**：前端看到 ``token_expired`` 知道该重新登录，
    看到 ``invalid_token`` 知道是头部拼错或换了密钥。
    """
    try:
        claims = pyjwt.decode(token, secret, algorithms=[_ALGORITHM])
    except pyjwt.ExpiredSignatureError as exc:
        raise ApiError(401, "token_expired", "登录已过期，请重新登录") from exc
    except pyjwt.PyJWTError as exc:
        raise ApiError(401, "invalid_token", "登录凭据无效") from exc

    if claims.get("typ") != _TOKEN_TYPE:
        raise ApiError(401, "invalid_token", "登录凭据类型不正确")
    if not claims.get("sub"):
        raise ApiError(401, "invalid_token", "登录凭据缺少用户标识")
    return claims
