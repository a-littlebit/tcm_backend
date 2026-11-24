"""密码哈希：自带参数、可验证、错密码不通过、同一密码两次哈希不同（有盐）。"""

from tcm_api.security import hash_password, verify_password


def test_hash_then_verify() -> None:
    hashed = hash_password("correct horse battery")
    assert hashed.startswith("scrypt$")
    assert verify_password("correct horse battery", hashed) is True


def test_wrong_password_rejected() -> None:
    hashed = hash_password("abc12345")
    assert verify_password("abc12346", hashed) is False


def test_salt_makes_hashes_differ() -> None:
    assert hash_password("abc12345") != hash_password("abc12345")


def test_malformed_hash_is_rejected_not_raised() -> None:
    assert verify_password("abc12345", "not-a-hash") is False
    assert verify_password("abc12345", "") is False


import time

import jwt as pyjwt
import pytest

from tcm_api.errors import ApiError
from tcm_api.security import decode_token, encode_token

SECRET = "test-secret-at-least-32-characters-long"


def test_encode_decode_roundtrip() -> None:
    token, expires_at = encode_token("user-1", "doctor_li", SECRET, ttl_hours=12)
    claims = decode_token(token, SECRET)

    assert expires_at.tzinfo is not None

    assert claims["sub"] == "user-1"
    assert claims["usr"] == "doctor_li"
    assert claims["typ"] == "access"
    assert claims["exp"] > claims["iat"]


def test_expired_token_rejected() -> None:
    expired = pyjwt.encode(
        {"sub": "u", "usr": "n", "typ": "access",
         "iat": int(time.time()) - 7200, "exp": int(time.time()) - 3600},
        SECRET, algorithm="HS256",
    )
    with pytest.raises(ApiError) as info:
        decode_token(expired, SECRET)
    assert info.value.code == "token_expired"
    assert info.value.status == 401


def test_wrong_signature_rejected() -> None:
    token, _ = encode_token("u", "n", SECRET, ttl_hours=12)
    with pytest.raises(ApiError) as info:
        decode_token(token, "another-secret-at-least-32-characters")
    assert info.value.code == "invalid_token"


def test_wrong_typ_rejected() -> None:
    refresh = pyjwt.encode(
        {"sub": "u", "usr": "n", "typ": "refresh",
         "iat": int(time.time()), "exp": int(time.time()) + 3600},
        SECRET, algorithm="HS256",
    )
    with pytest.raises(ApiError) as info:
        decode_token(refresh, SECRET)
    assert info.value.code == "invalid_token"
