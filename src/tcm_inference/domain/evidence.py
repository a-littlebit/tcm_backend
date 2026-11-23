from typing import Literal

from pydantic import BaseModel, Field

Source = Literal["text", "click", "tongue_model", "pulse_device", "doctor"]


class Evidence(BaseModel):
    atom_id: str
    source: Source
    confidence: float = Field(ge=0, le=1)
    raw: str | None = None
    model_version: str | None = None
    corrected_from: str | None = None
