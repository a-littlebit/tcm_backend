import json

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from tcm_agent.events import done

from ...container import Container
from ...deps import Doctor, current_doctor, get_container
from ...errors import ApiError
from .schemas import (
    CreateSessionRequest,
    EmrPatch,
    EvidencePatch,
    FormulaSelectionPatch,
    MessageRequest,
    ModalityRequest,
)
from .service import AgentService

router = APIRouter(prefix="/api/v1", tags=["agent"])

SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _stream_response(body) -> StreamingResponse:
    return StreamingResponse(body, media_type="text/event-stream", headers=SSE_HEADERS)


# ---- 会话集合 ----
# 注意：这两条必须声明在 /sessions/{session_id} 之前。FastAPI 按声明顺序匹配，
# 否则 GET /sessions 会被当成 session_id="sessions"，永远进不到这里。


@router.post("/sessions", status_code=201)
def create_session(
    body: CreateSessionRequest,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return AgentService(container).create_session(
        doctor, body.title, body.patient_id
    )


@router.get("/sessions")
def list_sessions(
    limit: int = Query(20),
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return AgentService(container).list_sessions(doctor, limit)


@router.get("/sessions/{session_id}")
def get_session(
    session_id: str,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return AgentService(container).snapshot(session_id, doctor)


@router.post("/sessions/{session_id}/messages")
async def post_message(
    session_id: str,
    body: MessageRequest,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> StreamingResponse:
    service = AgentService(container)
    run = service.start_run(session_id, body.text, doctor)

    async def frames():
        yield _sse("run_started", {"run_id": run.run_id, "turn": run.turn})
        async for event in container.hub.subscribe(run, from_begin=True):
            yield event.to_sse()

    return _stream_response(frames())


@router.get("/sessions/{session_id}/stream")
async def get_stream(
    session_id: str,
    origin: str = Query("begin", alias="from"),
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> StreamingResponse:
    if origin not in ("begin", "now"):
        raise ApiError(422, "invalid_query", "from 只能是 begin 或 now")
    service = AgentService(container)
    run = service.current_run(session_id, doctor)

    async def frames():
        if run is None:
            yield done().to_sse()
            return
        async for event in container.hub.subscribe(
            run, from_begin=(origin == "begin")
        ):
            yield event.to_sse()

    return _stream_response(frames())


@router.patch("/sessions/{session_id}/evidence")
async def patch_evidence(
    session_id: str,
    body: EvidencePatch,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return await AgentService(container).patch_evidence(session_id, body, doctor)


@router.patch("/sessions/{session_id}/formula-selection")
async def patch_formula_selection(
    session_id: str,
    body: FormulaSelectionPatch,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return await AgentService(container).select_formula(session_id, body, doctor)


@router.patch("/sessions/{session_id}/emr")
async def patch_emr(
    session_id: str,
    body: EmrPatch,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return await AgentService(container).patch_emr(session_id, body, doctor)


@router.patch("/sessions/{session_id}/emr")
async def patch_emr(
    session_id: str,
    body: EmrPatch,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return await AgentService(container).patch_emr(session_id, body, doctor)


@router.post("/sessions/{session_id}/modality")
async def post_modality(
    session_id: str,
    body: ModalityRequest,
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return await AgentService(container).upload_modality(session_id, body, doctor)


@router.get("/catalog/atoms/search")
def search_catalog_atoms(
    q: str = Query("", max_length=200),
    top_k: int = Query(20, ge=1, le=50),
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return AgentService(container).search_atoms(q, top_k)


@router.get("/catalog/atoms")
def get_catalog(
    container: Container = Depends(get_container),
    doctor: Doctor = Depends(current_doctor),
) -> dict:
    return AgentService(container).catalog()
