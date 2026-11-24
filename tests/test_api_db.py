from pathlib import Path

from tcm_api.db import AppDB


def _db(tmp_path: Path) -> AppDB:
    db = AppDB(tmp_path / "app.db")
    db.migrate()
    return db


def test_migrate_is_idempotent(tmp_path) -> None:
    db = _db(tmp_path)
    assert db.schema_version() == 1
    db.migrate()  # 再跑一次不报错
    assert db.schema_version() == 1
    db.close()


def test_save_payload_is_idempotent_per_session_kind_sha(tmp_path) -> None:
    db = _db(tmp_path)
    body = '{"schema_version": "tongue_atoms.v1"}'

    first = db.save_payload("s1", "tongue", body)
    second = db.save_payload("s1", "tongue", body)
    other = db.save_payload("s2", "tongue", body)

    assert first == second
    assert first != other
    assert db.get_payload(first) == body
    db.close()
