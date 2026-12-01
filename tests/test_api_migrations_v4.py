"""v4：量表、体质自检、脉象记录三张表。"""

from __future__ import annotations

from pathlib import Path

from tcm_api import migrations
from tcm_api.db import AppDB
from tcm_api.migrations import LATEST


def _db(tmp_path: Path) -> AppDB:
    db = AppDB(tmp_path / "app.db")
    db.migrate()
    return db


def test_reaches_v4(tmp_path) -> None:
    db = _db(tmp_path)
    assert db.schema_version() == LATEST
    tables = {
        row[0] for row in db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    assert {"scale_attempt", "constitution_assessment", "pulse_record"} <= tables
    db.close()


def test_indexes_exist(tmp_path) -> None:
    db = _db(tmp_path)
    indexes = {
        row[0] for row in db._conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index'"
        )
    }
    assert {
        "idx_scale_patient", "idx_constitution_patient",
        "idx_pulse_patient", "idx_pulse_session",
    } <= indexes
    db.close()


def test_v3_data_survives_upgrade_to_v4(tmp_path) -> None:
    """升级不能动既有列与既有行。"""
    db = AppDB(tmp_path / "app.db")
    for target, script in migrations.MIGRATIONS:
        if target <= 3:
            db._conn.executescript(script)
            db._conn.execute(
                "INSERT INTO app_meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (str(target),),
            )
            db._conn.commit()
    db._conn.execute(
        "INSERT INTO patient(id, owner_id, name, created_at, updated_at) "
        "VALUES('p1', 'u1', '张三', '2026-11-25', '2026-11-25')"
    )
    db._conn.commit()
    assert db.migrate() == LATEST
    assert db.get_patient("p1")["name"] == "张三"
    db.close()


def test_migrate_is_idempotent(tmp_path) -> None:
    db = _db(tmp_path)
    assert db.migrate() == LATEST
    assert db.schema_version() == LATEST
    db.close()
