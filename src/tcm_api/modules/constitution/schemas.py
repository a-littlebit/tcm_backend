"""体质作答：累计答案整份提交。"""

from pydantic import BaseModel, Field


class ConstitutionAnswer(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
