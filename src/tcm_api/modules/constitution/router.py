"""体质自检端点。"""

from fastapi import APIRouter, Depends

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from .schemas import ConstitutionAnswer
from .service import ConstitutionService

router = APIRouter(prefix="/api/v1", tags=["constitution"])


@router.post("/patients/{patient_id}/constitution/answer")
def answer(
    patient_id: str,
    body: ConstitutionAnswer,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return ConstitutionService(container).answer(patient_id, body, doctor)


@router.get("/patients/{patient_id}/constitution")
def list_assessments(
    patient_id: str,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return ConstitutionService(container).list(patient_id, doctor)
