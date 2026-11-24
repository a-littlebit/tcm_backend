"""应用数据库：与 LangGraph 的 checkpoint 分文件，互不干扰。"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import migrations

_USER_COLUMNS = "id, username, display_name, created_at"
_USER_WITH_HASH = "id, username, password_hash, display_name, created_at"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _row_to_dict(row, columns: str) -> dict | None:
    """``columns`` 是同一份 SQL 列清单的字符串，用它给 row 起名，避免手写下标。"""
    if row is None:
        return None
    return dict(zip([c.strip() for c in columns.split(",")], row))


class AppDB:
    def __init__(self, path: str | Path) -> None:
        target = str(path)
        if target != ":memory:":
            Path(target).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(target, check_same_thread=False)
        self._lock = threading.Lock()

    def migrate(self) -> int:
        with self._lock:
            return migrations.apply(self._conn)

    def schema_version(self) -> int:
        with self._lock:
            return migrations.current_version(self._conn)

    def save_payload(self, session_id: str, kind: str, body: str) -> str:
        """按 (session_id, kind, sha256) 幂等：同一份内容重复上传复用同一 id。"""
        digest = hashlib.sha256(body.encode("utf-8")).hexdigest()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id FROM raw_payload "
                "WHERE session_id = ? AND kind = ? AND sha256 = ?",
                (session_id, kind, digest),
            ).fetchone()
            if row:
                return str(row[0])
            payload_id = uuid.uuid4().hex
            self._conn.execute(
                "INSERT INTO raw_payload(id, session_id, kind, sha256, body, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    payload_id,
                    session_id,
                    kind,
                    digest,
                    body,
                    datetime.now(timezone.utc).isoformat(timespec="seconds"),
                ),
            )
            return payload_id

    def get_payload(self, payload_id: str) -> str | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT body FROM raw_payload WHERE id = ?", (payload_id,)
            ).fetchone()
        return str(row[0]) if row else None

    # ---- user ----

    def create_user(self, username: str, password_hash: str, display_name: str) -> dict:
        """建用户；用户名重复抛 ``ValueError``（由 service 映射成 409）。"""
        user_id = uuid.uuid4().hex
        created_at = _now()
        with self._lock, self._conn:
            exists = self._conn.execute(
                "SELECT 1 FROM user WHERE username = ?", (username,)
            ).fetchone()
            if exists:
                raise ValueError(f"用户名已存在：{username}")
            self._conn.execute(
                "INSERT INTO user(id, username, password_hash, display_name, created_at) "
                "VALUES (?, ?, ?, ?, ?)",
                (user_id, username, password_hash, display_name, created_at),
            )
        return {
            "id": user_id,
            "username": username,
            "display_name": display_name,
            "created_at": created_at,
        }

    def get_user(self, user_id: str) -> dict | None:
        """常规读法：**不带** ``password_hash``。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_USER_COLUMNS} FROM user WHERE id = ?", (user_id,)
            ).fetchone()
        return _row_to_dict(row, _USER_COLUMNS)

    def get_user_by_username_with_hash(self, username: str) -> dict | None:
        """登录校验专用：唯一带出 ``password_hash`` 的读法。"""
        with self._lock:
            row = self._conn.execute(
                f"SELECT {_USER_WITH_HASH} FROM user WHERE username = ?", (username,)
            ).fetchone()
        return _row_to_dict(row, _USER_WITH_HASH)

    def update_display_name(self, user_id: str, display_name: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE user SET display_name = ? WHERE id = ?",
                (display_name, user_id),
            )

    def update_password(self, user_id: str, password_hash: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE user SET password_hash = ? WHERE id = ?",
                (password_hash, user_id),
            )

    # ---- session ----

    _SESSION_COLUMNS = "id, owner_id, title, patient_id, created_at, updated_at"

    _PATIENT_COLUMNS = (
        "id, owner_id, name, gender, age, phone, "
        "past_history, allergy, note, created_at, updated_at"
    )

    def create_session(
        self, owner_id: str, title: str = "", patient_id: str | None = None
    ) -> dict:
        session_id = uuid.uuid4().hex
        now = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO session"
                "(id, owner_id, title, patient_id, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (session_id, owner_id, title, patient_id, now, now),
            )
        return {
            "id": session_id,
            "owner_id": owner_id,
            "title": title,
            "patient_id": patient_id,
            "created_at": now,
            "updated_at": now,
        }

    def get_session(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._SESSION_COLUMNS} FROM session WHERE id = ?",
                (session_id,),
            ).fetchone()
        return _row_to_dict(row, self._SESSION_COLUMNS)

    def list_sessions(self, owner_id: str, *, limit: int = 20) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._SESSION_COLUMNS} FROM session "
                "WHERE owner_id = ? ORDER BY updated_at DESC, id DESC LIMIT ?",
                (owner_id, limit),
            ).fetchall()
        return [_row_to_dict(r, self._SESSION_COLUMNS) for r in rows]

    def count_sessions(self, owner_id: str) -> int:
        with self._lock:
            row = self._conn.execute(
                "SELECT count(*) FROM session WHERE owner_id = ?", (owner_id,)
            ).fetchone()
        return int(row[0])

    def touch_session(self, session_id: str) -> None:
        """更新活跃时间：列表排序靠它，不读 checkpoint。"""
        with self._lock, self._conn:
            self._conn.execute(
                "UPDATE session SET updated_at = ? WHERE id = ?",
                (_now(), session_id),
            )

    # ---- 患者 ----

    def create_patient(self, owner_id: str, **fields) -> dict:
        patient_id = uuid.uuid4().hex
        now = _now()
        values = {
            "id": patient_id,
            "owner_id": owner_id,
            "name": fields.get("name", ""),
            "gender": fields.get("gender", ""),
            "age": fields.get("age"),
            "phone": fields.get("phone", ""),
            "past_history": fields.get("past_history", ""),
            "allergy": fields.get("allergy", ""),
            "note": fields.get("note", ""),
            "created_at": now,
            "updated_at": now,
        }
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO patient({columns}) VALUES ({marks})",
                tuple(values.values()),
            )
        return values

    def get_patient(self, patient_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._PATIENT_COLUMNS} FROM patient WHERE id = ?",
                (patient_id,),
            ).fetchone()
        return _row_to_dict(row, self._PATIENT_COLUMNS)

    def list_patients(
        self, owner_id: str, *, query: str = "", limit: int = 20
    ) -> list[dict]:
        sql = f"SELECT {self._PATIENT_COLUMNS} FROM patient WHERE owner_id = ?"
        params: list = [owner_id]
        if query:
            sql += " AND name LIKE ?"
            params.append(f"%{query}%")
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_dict(r, self._PATIENT_COLUMNS) for r in rows]

    def update_patient(self, patient_id: str, fields: dict) -> dict | None:
        allowed = {"name", "gender", "age", "phone", "past_history", "allergy", "note"}
        patch = {k: v for k, v in fields.items() if k in allowed}
        if patch:
            patch["updated_at"] = _now()
            assignments = ", ".join(f"{k} = ?" for k in patch)
            with self._lock, self._conn:
                self._conn.execute(
                    f"UPDATE patient SET {assignments} WHERE id = ?",
                    (*patch.values(), patient_id),
                )
        return self.get_patient(patient_id)

    def session_counts_by_patient(self, owner_id: str) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT patient_id, COUNT(*) FROM session "
                "WHERE owner_id = ? AND patient_id IS NOT NULL "
                "GROUP BY patient_id",
                (owner_id,),
            ).fetchall()
        return {str(pid): int(count) for pid, count in rows}

    def last_session_at(self, owner_id: str) -> dict[str, str]:
        """患者 → 最近一次会话时间，供患者列表排序。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT patient_id, MAX(updated_at) FROM session "
                "WHERE owner_id = ? AND patient_id IS NOT NULL GROUP BY patient_id",
                (owner_id,),
            ).fetchall()
        return {str(pid): str(ts) for pid, ts in rows}

    # ---- 患者 ----

    def create_patient(self, owner_id: str, **fields) -> dict:
        patient_id = uuid.uuid4().hex
        now = _now()
        values = {
            "id": patient_id,
            "owner_id": owner_id,
            "name": fields.get("name", ""),
            "gender": fields.get("gender", ""),
            "age": fields.get("age"),
            "phone": fields.get("phone", ""),
            "past_history": fields.get("past_history", ""),
            "allergy": fields.get("allergy", ""),
            "note": fields.get("note", ""),
            "created_at": now,
            "updated_at": now,
        }
        columns = ", ".join(values)
        marks = ", ".join("?" for _ in values)
        with self._lock, self._conn:
            self._conn.execute(
                f"INSERT INTO patient({columns}) VALUES ({marks})",
                tuple(values.values()),
            )
        return values

    def get_patient(self, patient_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._PATIENT_COLUMNS} FROM patient WHERE id = ?",
                (patient_id,),
            ).fetchone()
        return _row_to_dict(row, self._PATIENT_COLUMNS)

    def list_patients(
        self, owner_id: str, *, query: str = "", limit: int = 20
    ) -> list[dict]:
        sql = f"SELECT {self._PATIENT_COLUMNS} FROM patient WHERE owner_id = ?"
        params: list = [owner_id]
        if query:
            sql += " AND name LIKE ?"
            params.append(f"%{query}%")
        sql += " ORDER BY updated_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_dict(r, self._PATIENT_COLUMNS) for r in rows]

    def update_patient(self, patient_id: str, fields: dict) -> dict | None:
        allowed = {"name", "gender", "age", "phone", "past_history", "allergy", "note"}
        patch = {k: v for k, v in fields.items() if k in allowed}
        if patch:
            patch["updated_at"] = _now()
            assignments = ", ".join(f"{k} = ?" for k in patch)
            with self._lock, self._conn:
                self._conn.execute(
                    f"UPDATE patient SET {assignments} WHERE id = ?",
                    (*patch.values(), patient_id),
                )
        return self.get_patient(patient_id)

    def session_counts_by_patient(self, owner_id: str) -> dict[str, int]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT patient_id, COUNT(*) FROM session "
                "WHERE owner_id = ? AND patient_id IS NOT NULL "
                "GROUP BY patient_id",
                (owner_id,),
            ).fetchall()
        return {str(pid): int(count) for pid, count in rows}

    def last_session_at(self, owner_id: str) -> dict[str, str]:
        """患者 → 最近一次会话时间，供患者列表排序。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT patient_id, MAX(updated_at) FROM session "
                "WHERE owner_id = ? AND patient_id IS NOT NULL GROUP BY patient_id",
                (owner_id,),
            ).fetchall()
        return {str(pid): str(ts) for pid, ts in rows}

    def close(self) -> None:
        with self._lock:
            self._conn.close()
