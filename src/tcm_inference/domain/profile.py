"""患者档案：安全校验唯一的人口学与既往史来源。

这些字段**只**来自医生填写的患者记录，绝不从对话里解析——文本到事实的
判断归 Agent，档案是结构化输入。
"""

from pydantic import BaseModel, Field


class PatientProfile(BaseModel):
    pregnant: bool = False
    lactating: bool = False
    menstruating: bool = False
    age: int | None = None
    sex: str = "unknown"
    # 既往史与过敏史原文，由医生在患者档案里填写
    conditions: list[str] = Field(default_factory=list)
