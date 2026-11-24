"""回溯聚合：脉象记录写入 + 后续的时间轴。"""

from __future__ import annotations

import json
from datetime import datetime, timezone

from ...container import Container
from ...deps import Doctor
from ...errors import ApiError


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def build_pulse_record(
    container: Container, doctor: Doctor, patient_id: str, session_id: str,
    payload_id: str, report: dict, atom_ids: list[str], unmapped: list[str],
) -> dict:
    """把报告拆成可索引的行；整份报告仍在 raw_payload，用 payload_id 回指。"""
    def _hand(value: object) -> str:
        source = value if isinstance(value, dict) else {}
        return json.dumps(
            {k: str(source.get(k, "") or "") for k in ("summary", "cun", "guan", "chi")},
            ensure_ascii=False,
        )

    heartrate = report.get("heartrate")
    try:
        heartrate = int(heartrate) if heartrate is not None else None
    except (TypeError, ValueError):
        heartrate = None

    return container.db.create_pulse_record(
        owner_id=doctor.id,
        patient_id=patient_id,
        session_id=session_id,
        payload_id=payload_id,
        heartrate=heartrate,
        summary=str(report.get("summary") or ""),
        atom_ids=json.dumps(atom_ids, ensure_ascii=False),
        unmapped=json.dumps(unmapped, ensure_ascii=False),
        hand_left=_hand(report.get("hand_left")),
        hand_right=_hand(report.get("hand_right")),
        taken_at=_now(),
    )


class ReviewService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def _patient(self, patient_id: str, doctor: Doctor) -> dict:
        row = self._container.db.get_patient(patient_id)
        if row is None or row["owner_id"] != doctor.id:
            raise ApiError(404, "patient_not_found", "患者不存在")
        return row

    def pulse_records(
        self, patient_id: str, doctor: Doctor, *, start: str | None,
        end: str | None, limit: int,
    ) -> dict:
        self._patient(patient_id, doctor)
        if not 1 <= limit <= 200:
            raise ApiError(422, "invalid_limit", "limit 必须在 1–200 之间")
        rows = self._container.db.list_pulse_records(
            patient_id, start=start, end=end, limit=limit
        )
        return {
            "records": [
                {
                    "id": r["id"], "session_id": r["session_id"],
                    "taken_at": r["taken_at"], "heartrate": r["heartrate"],
                    "summary": r["summary"],
                    "atom_ids": json.loads(r["atom_ids"]),
                    "unmapped": json.loads(r["unmapped"]),
                    "hand_left": json.loads(r["hand_left"]),
                    "hand_right": json.loads(r["hand_right"]),
                    "payload_id": r["payload_id"],
                }
                for r in rows
            ]
        }
