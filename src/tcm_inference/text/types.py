"""文本层的命中结果类型。"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class SymptomHit:
    """归一后的单个症状命中。

    ``match`` 记录证据来源方式，用于证据分级：
    exact 1.00 / defiller 0.90 / pattern 0.90 / fuzzy 0.75。
    低于 0.85 的不计入「确证原子」。
    """

    atom_id: str
    name: str
    source: str
    confidence: float = 1.0
    raw: str = ""
    span: tuple[int, int] | None = None
    match: str = ""

    @property
    def is_confirmed(self) -> bool:
        """是否计入「确证原子」。模糊命中只是线索，不足以支撑出方。"""
        return self.confidence >= 0.85
