from fastapi import APIRouter, Depends

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from .service import AgentService

router = APIRouter(prefix="/api/v1", tags=["agent"])


@router.get("/sessions/{session_id}")
def get_session(
    session_id: str,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return AgentService(container).snapshot(session_id)
