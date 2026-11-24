"""量表端点：定义、提交、读取。"""

from fastapi import APIRouter, Depends

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from . import definition
from .schemas import ScaleSubmission
from .service import ScaleService

router = APIRouter(prefix="/api/v1", tags=["scale"])


@router.get("/scales/effectiveness")
def effectiveness_definition() -> dict:
    return definition.payload()


@router.post("/sessions/{session_id}/scale", status_code=201)
def submit_scale(
    session_id: str,
    body: ScaleSubmission,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return ScaleService(container).submit(session_id, body, doctor)


@router.get("/sessions/{session_id}/scale")
def get_scale(
    session_id: str,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return ScaleService(container).get(session_id, doctor)
