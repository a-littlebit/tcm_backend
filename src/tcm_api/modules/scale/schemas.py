"""量表作答报文：只收原始答案，不收分数。"""

from pydantic import BaseModel, Field


class ScaleSubmission(BaseModel):
    answers: dict[str, int] = Field(default_factory=dict)
