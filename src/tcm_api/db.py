"""应用数据库：与 LangGraph 的 checkpoint 分文件，互不干扰。"""

from __future__ import annotations

import hashlib
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import migrations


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

    def close(self) -> None:
        with self._lock:
            self._conn.close()
