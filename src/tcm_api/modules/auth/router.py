from fastapi import APIRouter, Depends

from tcm_api.container import Container
from tcm_api.deps import Doctor, current_doctor, get_container

from .schemas import LoginRequest, RegisterRequest
from .service import AuthService

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/register", status_code=201)
def register(
    body: RegisterRequest, container: Container = Depends(get_container)
) -> dict:
    user = AuthService(container).register(
        body.username, body.password, body.display_name
    )
    return {"user": user}


@router.post("/login")
def login(body: LoginRequest, container: Container = Depends(get_container)) -> dict:
    return AuthService(container).login(body.username, body.password)


@router.get("/me")
def me(
    doctor: Doctor = Depends(current_doctor),
    container: Container = Depends(get_container),
) -> dict:
    return {"user": container.db.get_user(doctor.id)}
