"""患者路由：只服务当前医生。"""

from fastapi import APIRouter, Depends, Query

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from .schemas import PatientCreate, PatientPatch
from .service import PatientService

router = APIRouter(prefix="/api/v1", tags=["patient"])


@router.post("/patients", status_code=201)
def create_patient(
    body: PatientCreate,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return PatientService(container).create(doctor, body)


@router.get("/patients")
def list_patients(
    query: str = Query(""),
    limit: int = Query(20),
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return PatientService(container).list(doctor, query.strip(), limit)


@router.patch("/patients/{patient_id}")
def patch_patient(
    patient_id: str,
    body: PatientPatch,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return PatientService(container).patch(doctor, patient_id, body)
