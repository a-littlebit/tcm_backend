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

    def timeline(
        self, patient_id: str, doctor: Doctor, *, limit: int = 200
    ) -> dict:
        """一次请求返回就诊节点 + 三段趋势 + 体质摘要。

        按需聚合：不建汇总表。逐会话读 checkpoint（`SessionStore.snapshot_of`），
        scale / pulse / constitution 从各自的表读。只有一份真相，永不脏。
        """
        patient = self._patient(patient_id, doctor)
        if not 1 <= limit <= 200:
            raise ApiError(422, "invalid_limit", "limit 必须在 1–200 之间")

        rows = self._container.db.list_sessions_by_patient(patient_id, limit=limit)
        total_count = self._container.db.session_counts_by_patient(doctor.id).get(
            patient_id, 0
        )
        # db.list_sessions_by_patient 已按 created_at ASC, rowid ASC 排好。
        # 不要再用 uuid 重排：同秒建会话时 uuid 顺序≠插入顺序。

        scales = {
            r["session_id"]: r
            for r in self._container.db.list_scales_by_patient(patient_id)
        }
        pulses = self._container.db.pulse_by_session(patient_id)

        visits: list[dict] = []
        for row in rows:
            view = self._container.store.snapshot_of(row["id"])
            tongue = sorted({
                e.atom_id for e in view.evidence
                if e.atom_id.startswith("L1-T") and e.status == "active"
            })
            scale = scales.get(row["id"])
            pulse = pulses.get(row["id"])
            visits.append({
                "session_id": row["id"],
                "visited_at": row["created_at"],
                "stage": view.stage,
                "title": row["title"],
                "syndrome": (view.diagnosis.top or {}).get("name") or "",
                "formula": view.formulas.primary or "",
                "evidence_count": len([
                    e for e in view.evidence if e.status == "active"
                ]),
                "has_emr": view.emr is not None,
                "emr_version": view.emr.version if view.emr else None,
                "scale": ({
                    "total": json.loads(scale["scores"]).get("total"),
                    "domains": json.loads(scale["scores"]).get("domains", {}),
                    "filled_at": scale["filled_at"],
                } if scale else None),
                "pulse": ({
                    "summary": pulse["summary"],
                    "atoms": json.loads(pulse["atom_ids"]),
                    "taken_at": pulse["taken_at"],
                } if pulse else None),
                "tongue_atoms": tongue,
            })

        trends = self._build_trends(visits)
        constitutions = self._container.db.list_constitutions(patient_id)
        latest = constitutions[0] if constitutions else None

        return {
            "patient": {
                "id": patient["id"], "name": patient["name"],
                "gender": patient["gender"], "age": patient["age"],
                "past_history": patient["past_history"],
                "allergy": patient["allergy"],
            },
            "visits": list(reversed(visits)),       # 最近在上
            "trends": trends,                        # 时间正序
            "tongue_current": visits[-1]["tongue_atoms"] if visits else [],
            "constitution": {
                "latest": ({
                    "conclusion": latest["conclusion"],
                    "subtype": latest["subtype"],
                    "advice_key": latest["advice_key"],
                    "assessed_at": latest["assessed_at"],
                } if latest else None),
                "count": len(constitutions),
            },
            "truncated": total_count > limit,
        }

    @staticmethod
    def _build_trends(visits: list[dict]) -> dict:
        from .diff import tongue_diff

        scale = [
            {"at": v["visited_at"], "total": v["scale"]["total"],
             "domains": v["scale"]["domains"]}
            for v in visits if v["scale"] is not None
        ]
        pulse = [
            {"at": v["visited_at"], "summary": v["pulse"]["summary"],
             "atoms": v["pulse"]["atoms"]}
            for v in visits if v["pulse"] is not None
        ]
        tongue: list[dict] = []
        previous: list[str] | None = None
        for visit in visits:
            current = visit["tongue_atoms"]
            if not current:                 # 无舌象原子的就诊不进趋势
                continue
            item = tongue_diff(previous, current)
            item["at"] = visit["visited_at"]
            tongue.append(item)
            previous = current
        return {"scale": scale, "pulse": pulse, "tongue": tongue}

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
