from pathlib import Path

from tcm_api.db import AppDB


def _db(tmp_path: Path) -> AppDB:
    db = AppDB(tmp_path / "app.db")
    db.migrate()
    return db


def test_create_and_get_session(tmp_path) -> None:
    db = _db(tmp_path)
    row = db.create_session("owner-1", "周五门诊")

    assert row["owner_id"] == "owner-1"
    assert row["title"] == "周五门诊"
    assert db.get_session(row["id"])["owner_id"] == "owner-1"
    assert db.get_session("missing") is None
    db.close()


def test_touch_session_moves_updated_at(tmp_path) -> None:
    import time

    db = _db(tmp_path)
    row = db.create_session("owner-1", "")
    before = db.get_session(row["id"])["updated_at"]

    time.sleep(1.05)          # updated_at 精确到秒
    db.touch_session(row["id"])

    after = db.get_session(row["id"])["updated_at"]
    assert after > before
    db.close()


def test_list_sessions_is_owner_scoped_and_ordered(tmp_path) -> None:
    import time

    db = _db(tmp_path)
    a1 = db.create_session("owner-a", "A 的旧会话")
    time.sleep(1.05)
    a2 = db.create_session("owner-a", "A 的新会话")
    b1 = db.create_session("owner-b", "B 的会话")

    rows = db.list_sessions("owner-a", limit=10)
    assert [r["id"] for r in rows] == [a2["id"], a1["id"]]   # updated_at DESC
    assert all(r["owner_id"] == "owner-a" for r in rows)
    assert b1["id"] not in {r["id"] for r in rows}

    assert db.count_sessions("owner-a") == 2
    assert db.count_sessions("owner-b") == 1
    db.close()


def test_list_sessions_respects_limit(tmp_path) -> None:
    db = _db(tmp_path)
    for i in range(5):
        db.create_session("owner-a", f"会话{i}")

    assert len(db.list_sessions("owner-a", limit=2)) == 2
    db.close()
