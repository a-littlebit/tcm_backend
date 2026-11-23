"""ONNX 嵌入器的契约测试。

没有导出产物时跳过；真实跑过 ``etl.build_vectors`` 的环境里由
``TCM_EMBED_ONNX_PATH`` 指向 ``model.onnx``（或其目录）。
"""

from __future__ import annotations

import math
import os

import pytest

from tcm_inference.retrieval.embeddings import Embedder
from tcm_inference.retrieval.onnx_embed import OnnxEmbeddings

ONNX_PATH = os.environ.get("TCM_EMBED_ONNX_PATH")

pytestmark = pytest.mark.skipif(
    not ONNX_PATH, reason="未设置 TCM_EMBED_ONNX_PATH，跳过 ONNX 推理测试"
)


@pytest.fixture(scope="module")
def embedder() -> OnnxEmbeddings:
    return OnnxEmbeddings(ONNX_PATH)


def test_implements_embedder_protocol(embedder: OnnxEmbeddings) -> None:
    assert isinstance(embedder, Embedder)


def test_embed_query_shape_and_norm(embedder: OnnxEmbeddings) -> None:
    vec = embedder.embed_query("胃脘痞满")
    assert len(vec) == 512
    norm = math.sqrt(sum(x * x for x in vec))
    assert norm == pytest.approx(1.0, abs=1e-5)


def test_embed_documents_keeps_order_count(embedder: OnnxEmbeddings) -> None:
    rows = embedder.embed_documents(["a", "b"])
    assert len(rows) == 2
    assert all(len(row) == 512 for row in rows)
