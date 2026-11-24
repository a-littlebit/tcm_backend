"""回溯端点。"""

from fastapi import APIRouter, Depends, Query

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from .service import ReviewService

router = APIRouter(prefix="/api/v1", tags=["review"])


@router.get("/patients/{patient_id}/pulse-records")
def pulse_records(
    patient_id: str,
    start: str | None = Query(None, alias='from'),
    end: str | None = Query(None, alias='to'),
    limit: int = Query(50),
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return ReviewService(container).pulse_records(
        patient_id, doctor, start=start, end=end, limit=limit
    )

@router.get("/patients/{patient_id}/timeline")
def timeline(
    patient_id: str,
    limit: int = Query(200),
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return ReviewService(container).timeline(patient_id, doctor, limit=limit)
