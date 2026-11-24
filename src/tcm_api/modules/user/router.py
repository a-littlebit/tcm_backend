from fastapi import APIRouter, Depends

from tcm_api.container import Container
from tcm_api.deps import Doctor, current_doctor, get_container

from .schemas import PasswordChange, ProfileUpdate
from .service import UserService

router = APIRouter(prefix="/api/v1", tags=["user"])


@router.patch("/me")
def update_me(
    body: ProfileUpdate,
    doctor: Doctor = Depends(current_doctor),
    container: Container = Depends(get_container),
) -> dict:
    user = UserService(container).update_display_name(doctor.id, body.display_name)
    return {"user": user}


@router.post("/me/password")
def change_password(
    body: PasswordChange,
    doctor: Doctor = Depends(current_doctor),
    container: Container = Depends(get_container),
) -> dict:
    UserService(container).change_password(
        doctor.id, body.old_password, body.new_password
    )
    return {"ok": True}
