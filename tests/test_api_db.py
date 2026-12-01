from pathlib import Path

from tcm_api.db import AppDB
from tcm_api.migrations import LATEST


def _db(tmp_path: Path) -> AppDB:
    db = AppDB(tmp_path / "app.db")
    db.migrate()
    return db


def test_migrate_is_idempotent(tmp_path) -> None:
    db = _db(tmp_path)
    assert db.schema_version() == LATEST
    db.migrate()  # 再跑一次不报错
    assert db.schema_version() == LATEST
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


def test_migration_reaches_latest(tmp_path) -> None:
    db = _db(tmp_path)
    assert db.schema_version() == LATEST

    tables = {
        row[0]
        for row in db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert {"patient", "user", "session", "raw_payload", "app_meta"} <= tables
    db.close()


def test_v1_data_survives_upgrade_to_latest(tmp_path) -> None:
    """已跑过 v1 的库升到最新版不能丢 raw_payload 数据。"""
    from tcm_api import migrations

    db = AppDB(tmp_path / "app.db")
    db._conn.executescript(migrations.SCHEMA_V1)
    db._conn.execute(
        "INSERT INTO app_meta(key, value) VALUES('schema_version', '1')"
    )
    db._conn.commit()
    db._conn.execute(
        "INSERT INTO raw_payload(id, session_id, kind, sha256, body, created_at) "
        "VALUES('p1', 's1', 'tongue', 'x', '{}', '2026-11-24')"
    )
    db._conn.commit()

    assert db.migrate() == LATEST
    assert db.get_payload("p1") == "{}"
    db.close()
