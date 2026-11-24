"""能力探测：只回答"这台机器会什么"，不碰容器与鉴权。

云端算力不足，舌象推理只在本地客户端（``tcm_backend/client``）运行；
这里恒返回不可用，让前端把入口收起来，同时保持两端接口同形。
"""

from fastapi import APIRouter

router = APIRouter(prefix="/api/v1", tags=["ops"])


@router.get("/capabilities")
def capabilities() -> dict:
    return {
        "backend": "inference",
        "tongue": {
            "available": False,
            "reason": "remote_unsupported",
            "message": "云端算力不足，舌象只在本地客户端识别",
            "schema_version": "tongue_atoms.v1",
            "archive": False,
            "models": None,
        },
    }
