"""FastAPI 依赖与鉴权接缝。

``current_doctor`` 现在是固定实现；换成真实登录时只改这个函数，路由签名不动。
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from .container import Container


@dataclass(frozen=True)
class Doctor:
    id: str
    name: str


_DEMO_DOCTOR = Doctor(id="doctor-demo", name="演示医生")


def get_container(request: Request) -> Container:
    return request.app.state.container


def current_doctor() -> Doctor:
    return _DEMO_DOCTOR
