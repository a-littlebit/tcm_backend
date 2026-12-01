"""应用数据库：与 LangGraph 的 checkpoint 分文件，互不干扰。"""

from __future__ import annotations

import hashlib
import json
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

    # ---- 用户自定义大模型 ----

    _LLM_COLUMNS = "owner_id, base_url, model, api_key, updated_at"

    def get_llm_config(self, owner_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._LLM_COLUMNS} FROM user_llm_config WHERE owner_id = ?",
                (owner_id,),
            ).fetchone()
        return _row_to_dict(row, self._LLM_COLUMNS)

    def save_llm_config(
        self, owner_id: str, base_url: str, model: str, api_key: str
    ) -> dict:
        updated_at = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO user_llm_config(owner_id, base_url, model, api_key, updated_at) "
                "VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(owner_id) DO UPDATE SET "
                "base_url = excluded.base_url, model = excluded.model, "
                "api_key = excluded.api_key, updated_at = excluded.updated_at",
                (owner_id, base_url, model, api_key, updated_at),
            )
        return {
            "owner_id": owner_id,
            "base_url": base_url,
            "model": model,
            "api_key": api_key,
            "updated_at": updated_at,
        }

    def delete_llm_config(self, owner_id: str) -> None:
        with self._lock, self._conn:
            self._conn.execute(
                "DELETE FROM user_llm_config WHERE owner_id = ?", (owner_id,)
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

    def first_session_at_by_patient(self, owner_id: str) -> dict[str, str]:
        """患者 → 最近一次会话的创建时间（就诊日期）。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT patient_id, MAX(created_at) FROM session "
                "WHERE owner_id = ? AND patient_id IS NOT NULL GROUP BY patient_id",
                (owner_id,),
            ).fetchall()
        return {str(pid): str(ts) for pid, ts in rows}

    def list_sessions_by_patient(
        self, patient_id: str, *, limit: int = 200
    ) -> list[dict]:
        """按就诊时间正序返回（created_at 是「这次就诊开始」的时间）。

        rowid 兜底：同一秒建两次会话时 uuid 排序会打乱时间轴。
        """
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._SESSION_COLUMNS} FROM session "
                "WHERE patient_id = ? ORDER BY created_at ASC, rowid ASC LIMIT ?",
                (patient_id, limit),
            ).fetchall()
        return [_row_to_dict(r, self._SESSION_COLUMNS) for r in rows]

    # ---- 量表 ----

    _SCALE_COLUMNS = (
        "id, owner_id, patient_id, session_id, scale_id, scale_version, "
        "answers, scores, filled_at, created_at"
    )

    def upsert_scale(
        self, *, owner_id: str, patient_id: str, session_id: str,
        scale_id: str, scale_version: str, answers: str, scores: str,
        filled_at: str,
    ) -> dict:
        """一次就诊最多一份：先查后写。覆盖时保留首次 created_at。"""
        now = _now()
        with self._lock, self._conn:
            row = self._conn.execute(
                "SELECT id FROM scale_attempt WHERE session_id = ? AND scale_id = ?",
                (session_id, scale_id),
            ).fetchone()
            if row is None:
                attempt_id = uuid.uuid4().hex
                self._conn.execute(
                    "INSERT INTO scale_attempt"
                    "(id, owner_id, patient_id, session_id, scale_id, "
                    " scale_version, answers, scores, filled_at, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (attempt_id, owner_id, patient_id, session_id, scale_id,
                     scale_version, answers, scores, filled_at, now),
                )
            else:
                attempt_id = row[0]
                self._conn.execute(
                    "UPDATE scale_attempt SET patient_id = ?, scale_version = ?, "
                    "answers = ?, scores = ?, filled_at = ? WHERE id = ?",
                    (patient_id, scale_version, answers, scores, filled_at,
                     attempt_id),
                )
        return self.get_scale(attempt_id)

    def get_scale(self, attempt_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._SCALE_COLUMNS} FROM scale_attempt WHERE id = ?",
                (attempt_id,),
            ).fetchone()
        return _row_to_dict(row, self._SCALE_COLUMNS)

    def get_scale_by_session(self, session_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._SCALE_COLUMNS} FROM scale_attempt "
                "WHERE session_id = ? ORDER BY filled_at DESC LIMIT 1",
                (session_id,),
            ).fetchone()
        return _row_to_dict(row, self._SCALE_COLUMNS)

    def list_scales_by_patient(self, patient_id: str) -> list[dict]:
        """按作答时间正序返回，供时间轴按 session_id 取值。"""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._SCALE_COLUMNS} FROM scale_attempt "
                "WHERE patient_id = ? ORDER BY filled_at ASC",
                (patient_id,),
            ).fetchall()
        return [_row_to_dict(r, self._SCALE_COLUMNS) for r in rows]

    def latest_scale_totals(self, owner_id: str) -> dict[str, int]:
        """患者 → 最近一份量表总分，供患者列表。"""
        with self._lock:
            rows = self._conn.execute(
                "SELECT patient_id, scores FROM scale_attempt "
                "WHERE owner_id = ? ORDER BY filled_at ASC",
                (owner_id,),
            ).fetchall()
        result: dict[str, int] = {}
        for patient_id, scores in rows:
            try:
                total = json.loads(scores).get("total")
            except (TypeError, ValueError):
                continue
            if isinstance(total, int):
                result[str(patient_id)] = total
        return result

    # ---- 体质自检 ----

    _CONSTITUTION_COLUMNS = (
        "id, owner_id, patient_id, answers, total_score, conclusion, "
        "subtype, advice_key, assessed_at, created_at"
    )

    def create_constitution(
        self, *, owner_id: str, patient_id: str, answers: str,
        total_score: int, conclusion: str, subtype: str, advice_key: str,
        assessed_at: str,
    ) -> dict:
        record_id = uuid.uuid4().hex
        now = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO constitution_assessment"
                "(id, owner_id, patient_id, answers, total_score, conclusion, "
                " subtype, advice_key, assessed_at, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (record_id, owner_id, patient_id, answers, total_score,
                 conclusion, subtype, advice_key, assessed_at, now),
            )
        return self.get_constitution(record_id)

    def get_constitution(self, record_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._CONSTITUTION_COLUMNS} "
                "FROM constitution_assessment WHERE id = ?",
                (record_id,),
            ).fetchone()
        return _row_to_dict(row, self._CONSTITUTION_COLUMNS)

    def list_constitutions(self, patient_id: str) -> list[dict]:
        """倒序：最近一次在最前。"""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._CONSTITUTION_COLUMNS} "
                "FROM constitution_assessment WHERE patient_id = ? "
                "ORDER BY assessed_at DESC, id DESC",
                (patient_id,),
            ).fetchall()
        return [_row_to_dict(r, self._CONSTITUTION_COLUMNS) for r in rows]

    # ---- 脉象记录 ----

    _PULSE_COLUMNS = (
        "id, owner_id, patient_id, session_id, payload_id, heartrate, summary, "
        "atom_ids, unmapped, hand_left, hand_right, taken_at, created_at"
    )

    def create_pulse_record(
        self, *, owner_id: str, patient_id: str, session_id: str,
        payload_id: str, heartrate: int | None, summary: str, atom_ids: str,
        unmapped: str, hand_left: str, hand_right: str, taken_at: str,
    ) -> dict:
        record_id = uuid.uuid4().hex
        now = _now()
        with self._lock, self._conn:
            self._conn.execute(
                "INSERT INTO pulse_record"
                "(id, owner_id, patient_id, session_id, payload_id, heartrate, "
                " summary, atom_ids, unmapped, hand_left, hand_right, "
                " taken_at, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (record_id, owner_id, patient_id, session_id, payload_id,
                 heartrate, summary, atom_ids, unmapped, hand_left, hand_right,
                 taken_at, now),
            )
        return self.get_pulse_record(record_id)

    def get_pulse_record(self, record_id: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                f"SELECT {self._PULSE_COLUMNS} FROM pulse_record WHERE id = ?",
                (record_id,),
            ).fetchone()
        return _row_to_dict(row, self._PULSE_COLUMNS)

    def list_pulse_records(
        self, patient_id: str, *, start: str | None = None,
        end: str | None = None, limit: int = 50,
    ) -> list[dict]:
        sql = f"SELECT {self._PULSE_COLUMNS} FROM pulse_record WHERE patient_id = ?"
        params: list = [patient_id]
        if start:
            sql += " AND taken_at >= ?"
            params.append(start)
        if end:
            sql += " AND taken_at <= ?"
            params.append(end)
        sql += " ORDER BY taken_at DESC, id DESC LIMIT ?"
        params.append(limit)
        with self._lock:
            rows = self._conn.execute(sql, tuple(params)).fetchall()
        return [_row_to_dict(r, self._PULSE_COLUMNS) for r in rows]

    def pulse_by_session(self, patient_id: str) -> dict[str, dict]:
        """患者 → `{session_id: 最近一条脉象}`，时间轴批量取值用。"""
        with self._lock:
            rows = self._conn.execute(
                f"SELECT {self._PULSE_COLUMNS} FROM pulse_record "
                "WHERE patient_id = ? ORDER BY taken_at ASC",
                (patient_id,),
            ).fetchall()
        result: dict[str, dict] = {}
        for row in rows:
            record = _row_to_dict(row, self._PULSE_COLUMNS)
            result[record["session_id"]] = record
        return result

    def close(self) -> None:
        with self._lock:
            self._conn.close()
