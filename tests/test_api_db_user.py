from pathlib import Path

import pytest

from tcm_api.db import AppDB


def _db(tmp_path: Path) -> AppDB:
    db = AppDB(tmp_path / "app.db")
    db.migrate()
    return db


def test_create_and_fetch_user(tmp_path) -> None:
    db = _db(tmp_path)
    user = db.create_user("doctor_li", "hash", "李医生")

    assert user["username"] == "doctor_li"
    assert user["display_name"] == "李医生"
    assert user["id"]
    assert "password_hash" not in user          # 别把哈希漏给上层

    assert db.get_user(user["id"])["username"] == "doctor_li"
    assert db.get_user_by_username_with_hash("doctor_li")["id"] == user["id"]
    assert db.get_user_by_username_with_hash("nobody") is None
    db.close()


def test_duplicate_username_is_rejected(tmp_path) -> None:
    db = _db(tmp_path)
    db.create_user("doctor_li", "hash", "")
    with pytest.raises(ValueError, match="已存在"):
        db.create_user("doctor_li", "hash2", "")
    db.close()


def test_update_display_name_and_password(tmp_path) -> None:
    db = _db(tmp_path)
    user = db.create_user("doctor_li", "old-hash", "李医生")

    db.update_display_name(user["id"], "李大夫")
    assert db.get_user(user["id"])["display_name"] == "李大夫"

    db.update_password(user["id"], "new-hash")
    assert db.get_user_by_username_with_hash("doctor_li")["password_hash"] == "new-hash"
    db.close()


def test_username_with_hash_is_opt_in(tmp_path) -> None:
    """校验密码要拿哈希，但常规读取不该带出来。"""
    db = _db(tmp_path)
    db.create_user("doctor_li", "hash", "")
    assert "password_hash" in db.get_user_by_username_with_hash("doctor_li")
    db.close()
