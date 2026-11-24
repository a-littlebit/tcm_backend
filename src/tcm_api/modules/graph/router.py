"""知识图谱预览路由：只读，不写任何状态。"""

from fastapi import APIRouter, Depends, Query

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from .service import GraphService

router = APIRouter(prefix="/api/v1", tags=["graph"])


@router.get("/graph/subgraph")
def get_subgraph(
    session_id: str | None = Query(None),
    depth: int = Query(2),
    limit: int = Query(80),
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return GraphService(container).subgraph(doctor, session_id, depth, limit)
