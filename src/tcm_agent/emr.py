"""电子病历：会话级文书，由 ``generate_emr`` 工具写入。

只存正文与生成元数据；患者表头（姓名/性别/年龄/电话/既往史/过敏史/医生签字）
由 API 层在读取时 join —— 推理层不感知患者实体。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class EmrDocument(BaseModel):
    chief_complaint: str = ""
    present_illness: str = ""
    diagnosis: str = ""
    treatment_principle: str = ""
    prescription: str = ""
    advice: str = ""
    sources: list[dict] = Field(default_factory=list)
    generated_at: str = ""
    edited_at: str | None = None
    version: int = 1
