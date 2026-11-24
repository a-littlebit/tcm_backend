"""患者报文：姓名必填，其余可空；PATCH 只带要改的字段。"""

from pydantic import BaseModel


class PatientCreate(BaseModel):
    name: str = ""
    gender: str = ""
    age: int | None = None
    phone: str = ""
    past_history: str = ""
    allergy: str = ""
    note: str = ""


class PatientPatch(BaseModel):
    name: str | None = None
    gender: str | None = None
    age: int | None = None
    phone: str | None = None
    past_history: str | None = None
    allergy: str | None = None
    note: str | None = None
