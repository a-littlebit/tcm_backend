"""患者表读写：归属、局部更新、会话计数。"""

from tcm_api.db import AppDB


def _db(tmp_path) -> AppDB:
    db = AppDB(tmp_path / "app.db")
    db.migrate()
    return db


def test_create_and_get_patient(tmp_path) -> None:
    db = _db(tmp_path)
    row = db.create_patient("u1", name="张三", gender="男", age=42, phone="139")
    assert row["name"] == "张三" and row["owner_id"] == "u1"
    assert db.get_patient(row["id"])["age"] == 42
    db.close()


def test_list_patients_filters_by_owner_and_query(tmp_path) -> None:
    db = _db(tmp_path)
    db.create_patient("u1", name="张三")
    db.create_patient("u1", name="李四")
    db.create_patient("u2", name="张三丰")

    rows = db.list_patients("u1")
    assert {r["name"] for r in rows} == {"张三", "李四"}
    assert [r["name"] for r in db.list_patients("u1", query="张")] == ["张三"]
    db.close()


def test_update_patient_is_partial(tmp_path) -> None:
    db = _db(tmp_path)
    row = db.create_patient("u1", name="张三", phone="139")
    updated = db.update_patient(row["id"], {"phone": "138"})
    assert updated["phone"] == "138" and updated["name"] == "张三"
    db.close()


def test_session_carries_patient_id(tmp_path) -> None:
    db = _db(tmp_path)
    patient = db.create_patient("u1", name="张三")
    session = db.create_session("u1", patient_id=patient["id"])
    assert db.get_session(session["id"])["patient_id"] == patient["id"]
    db.close()


def test_count_sessions_per_patient(tmp_path) -> None:
    db = _db(tmp_path)
    patient = db.create_patient("u1", name="张三")
    db.create_session("u1", patient_id=patient["id"])
    db.create_session("u1", patient_id=patient["id"])
    db.create_session("u1")  # 无患者的会话不计入
    assert db.session_counts_by_patient("u1") == {patient["id"]: 2}
    db.close()
