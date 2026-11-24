"""调方建议端点。"""

from fastapi import APIRouter, Depends

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from .service import AdviceService

router = APIRouter(prefix="/api/v1", tags=["advice"])


@router.get("/sessions/{session_id}/advice")
def advice(
    session_id: str,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return AdviceService(container).get(session_id, doctor)
