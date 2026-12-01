"""app.db 的表结构版本。只增不改：新模块加表时追加一条 MIGRATIONS。"""

from __future__ import annotations

import sqlite3

SCHEMA_V1 = """
CREATE TABLE IF NOT EXISTS raw_payload (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    kind        TEXT NOT NULL,
    sha256      TEXT NOT NULL,
    body        TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    UNIQUE (session_id, kind, sha256)
);
CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""

SCHEMA_V2 = """
CREATE TABLE IF NOT EXISTS user (
    id            TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name  TEXT NOT NULL DEFAULT '',
    created_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS session (
    id         TEXT PRIMARY KEY,
    owner_id   TEXT NOT NULL,
    title      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_session_owner
    ON session(owner_id, updated_at DESC);
"""

SCHEMA_V3 = """
CREATE TABLE IF NOT EXISTS patient (
    id           TEXT PRIMARY KEY,
    owner_id     TEXT NOT NULL,
    name         TEXT NOT NULL,
    gender       TEXT NOT NULL DEFAULT '',
    age          INTEGER,
    phone        TEXT NOT NULL DEFAULT '',
    past_history TEXT NOT NULL DEFAULT '',
    allergy      TEXT NOT NULL DEFAULT '',
    note         TEXT NOT NULL DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_patient_owner
    ON patient(owner_id, updated_at DESC);
ALTER TABLE session ADD COLUMN patient_id TEXT;
"""

SCHEMA_V4 = """
CREATE TABLE IF NOT EXISTS scale_attempt (
    id            TEXT PRIMARY KEY,
    owner_id      TEXT NOT NULL,
    patient_id    TEXT NOT NULL,
    session_id    TEXT NOT NULL,
    scale_id      TEXT NOT NULL,
    scale_version TEXT NOT NULL,
    answers       TEXT NOT NULL,
    scores        TEXT NOT NULL,
    filled_at     TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    UNIQUE (session_id, scale_id)
);
CREATE INDEX IF NOT EXISTS idx_scale_patient
    ON scale_attempt(patient_id, filled_at DESC);

CREATE TABLE IF NOT EXISTS constitution_assessment (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT NOT NULL,
    patient_id  TEXT NOT NULL,
    answers     TEXT NOT NULL,
    total_score INTEGER NOT NULL,
    conclusion  TEXT NOT NULL,
    subtype     TEXT NOT NULL DEFAULT '',
    advice_key  TEXT NOT NULL,
    assessed_at TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_constitution_patient
    ON constitution_assessment(patient_id, assessed_at DESC);

CREATE TABLE IF NOT EXISTS pulse_record (
    id         TEXT PRIMARY KEY,
    owner_id   TEXT NOT NULL,
    patient_id TEXT NOT NULL,
    session_id TEXT NOT NULL,
    payload_id TEXT NOT NULL,
    heartrate  INTEGER,
    summary    TEXT NOT NULL DEFAULT '',
    atom_ids   TEXT NOT NULL,
    unmapped   TEXT NOT NULL DEFAULT '[]',
    hand_left  TEXT NOT NULL DEFAULT '{}',
    hand_right TEXT NOT NULL DEFAULT '{}',
    taken_at   TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_pulse_patient
    ON pulse_record(patient_id, taken_at DESC);
CREATE INDEX IF NOT EXISTS idx_pulse_session
    ON pulse_record(session_id);
"""

SCHEMA_V5 = """
CREATE TABLE IF NOT EXISTS user_llm_config (
    owner_id   TEXT PRIMARY KEY,
    base_url   TEXT NOT NULL,
    model      TEXT NOT NULL,
    api_key    TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

MIGRATIONS: list[tuple[int, str]] = [
    (1, SCHEMA_V1), (2, SCHEMA_V2), (3, SCHEMA_V3), (4, SCHEMA_V4),
    (5, SCHEMA_V5),
]
LATEST = MIGRATIONS[-1][0]


def current_version(conn: sqlite3.Connection) -> int:
    """读已应用的版本；表还不存在时视为 0。"""
    try:
        row = conn.execute(
            "SELECT value FROM app_meta WHERE key = 'schema_version'"
        ).fetchone()
    except sqlite3.OperationalError:
        return 0
    return int(row[0]) if row else 0


def apply(conn: sqlite3.Connection) -> int:
    version = current_version(conn)
    for target, script in MIGRATIONS:
        if target <= version:
            continue
        conn.executescript(script)
        conn.execute(
            "INSERT INTO app_meta(key, value) VALUES('schema_version', ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (str(target),),
        )
        conn.commit()
        version = target
    return version
