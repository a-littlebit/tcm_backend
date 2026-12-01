from fastapi import APIRouter, Depends

from tcm_api.container import Container
from tcm_api.deps import Doctor, current_doctor, get_container

from .schemas import LlmConfigUpdate, PasswordChange, ProfileUpdate
from .service import UserService

router = APIRouter(prefix="/api/v1", tags=["user"])


@router.get("/me/llm-config")
def get_llm_config(
    doctor: Doctor = Depends(current_doctor),
    container: Container = Depends(get_container),
) -> dict:
    """当前生效的模型配置。``api_key`` 只回掩码，永不回明文。"""
    return container.llm_config.status(doctor.id)


@router.put("/me/llm-config")
def put_llm_config(
    body: LlmConfigUpdate,
    doctor: Doctor = Depends(current_doctor),
    container: Container = Depends(get_container),
) -> dict:
    return container.llm_config.save(
        doctor.id, body.base_url, body.model, body.api_key
    )


@router.delete("/me/llm-config")
def delete_llm_config(
    doctor: Doctor = Depends(current_doctor),
    container: Container = Depends(get_container),
) -> dict:
    """清空自定义配置，回退到环境变量里的默认模型。"""
    return container.llm_config.clear(doctor.id)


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
