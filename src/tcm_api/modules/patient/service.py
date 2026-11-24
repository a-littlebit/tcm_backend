"""患者业务：校验、归属、就诊次数。

归属不符一律 404（不泄露「这个患者存在但不属于你」），与会话同一口径。
"""

from ...container import Container
from ...deps import Doctor
from ...errors import ApiError
from .schemas import PatientCreate, PatientPatch


class PatientService:
    def __init__(self, container: Container) -> None:
        self._container = container

    def _validate(self, name: str, age: int | None) -> None:
        if not (name or "").strip():
            raise ApiError(422, "invalid_patient", "患者姓名不能为空")
        if age is not None and not 0 <= age <= 150:
            raise ApiError(422, "invalid_patient", "年龄需在 0–150 之间")

    def create(self, doctor: Doctor, body: PatientCreate) -> dict:
        self._validate(body.name, body.age)
        row = self._container.db.create_patient(
            doctor.id,
            name=body.name.strip(),
            gender=body.gender.strip(),
            age=body.age,
            phone=body.phone.strip(),
            past_history=body.past_history.strip(),
            allergy=body.allergy.strip(),
            note=body.note.strip(),
        )
        return {"patient": self._view(row, 0)}

    def list(self, doctor: Doctor, query: str = "", limit: int = 20) -> dict:
        if not 1 <= limit <= 50:
            raise ApiError(422, "invalid_query", "limit 必须在 1–50 之间")
        rows = self._container.db.list_patients(doctor.id, query=query, limit=limit)
        counts = self._container.db.session_counts_by_patient(doctor.id)
        # last_session_at 用 updated_at；患者列表要的是「最近一次就诊」，
        # 按会话创建时间重取，避免今天补记量表的旧就诊跳到最前。
        last_visit = self._container.db.first_session_at_by_patient(doctor.id)
        scale_totals = self._container.db.latest_scale_totals(doctor.id)
        rows.sort(key=lambda r: last_visit.get(r["id"], r["updated_at"]), reverse=True)
        return {
            "patients": [
                self._view(
                    r, counts.get(r["id"], 0),
                    last_visit=last_visit.get(r["id"]),
                    scale_total=scale_totals.get(r["id"]),
                )
                for r in rows
            ],
            "total": len(rows),
        }

    def get_owned(self, doctor: Doctor, patient_id: str) -> dict:
        row = self._container.db.get_patient(patient_id)
        if row is None or row["owner_id"] != doctor.id:
            raise ApiError(404, "patient_not_found", "患者不存在")
        return row

    def patch(self, doctor: Doctor, patient_id: str, body: PatientPatch) -> dict:
        self.get_owned(doctor, patient_id)
        fields = body.model_dump(exclude_none=True)
        if "name" in fields:
            self._validate(fields["name"], fields.get("age"))
        row = self._container.db.update_patient(patient_id, fields)
        counts = self._container.db.session_counts_by_patient(doctor.id)
        return {"patient": self._view(row, counts.get(patient_id, 0))}

    @staticmethod
    def _view(
        row: dict, visit_count: int,
        *, last_visit: str | None = None, scale_total: int | None = None,
    ) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "gender": row["gender"],
            "age": row["age"],
            "phone": row["phone"],
            "past_history": row["past_history"],
            "allergy": row["allergy"],
            "visit_count": visit_count,
            "last_visit": last_visit,
            "last_scale_total": scale_total,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
