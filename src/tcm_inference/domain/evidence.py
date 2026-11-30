from typing import Literal

from pydantic import BaseModel, Field

Source = Literal["text", "click", "tongue_model", "pulse_device", "doctor", "agent"]
"""证据来源。

``agent`` 专指「医生端 Agent 从患者原话里提取」，与医生手点（``doctor`` /
``click``）区分开：只有 ``agent`` 来源的症状允许被 Agent 自己删除。
"""

EvidenceStatus = Literal[
    "active", "denied_by_agent", "removed_by_agent", "removed_by_doctor"
]
"""证据状态。删除不销账：保留原值与来源，面板灰显，审计可回溯。"""


class Mention(BaseModel):
    """一句库外表述的原文留痕。不参与辨证，只用于红旗扫描与留档。"""

    mention_id: str
    text: str
    turn: int = 0


class Evidence(BaseModel):
    atom_id: str
    source: Source
    confidence: float = Field(ge=0, le=1)
    raw: str | None = None
    model_version: str | None = None
    corrected_from: str | None = None
    # 指向 app.db 里 raw_payload 表的主键；只有多模态识别会带
    raw_payload_ref: str | None = None
    status: EvidenceStatus = "active"
    reason: str = Field(default="", description="否认/撤回理由，留痕用")

    @property
    def active(self) -> bool:
        return self.status == "active"
