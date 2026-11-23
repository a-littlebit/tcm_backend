"""嵌入器协议：召回层唯一的向量入口。

真正的 ONNX 实现在 Task 12，本轮只定义契约，便于单测注入 FakeEmbedder。
实现方只要求同维、同尺度；短清单内部按余弦计算，不要求预归一化。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class Embedder(Protocol):
    """文本向量化。批量接口用于建索引，单条接口用于查询。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """把语料批量编码成向量，顺序与入参一致。"""
        ...

    def embed_query(self, text: str) -> list[float]:
        """把查询编码成与 ``embed_documents`` 同维的向量。"""
        ...
