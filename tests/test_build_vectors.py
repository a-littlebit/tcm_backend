"""``etl.build_vectors`` 的落盘契约：形状、计数、语料哈希。

不依赖 ONNX：注入确定性的 FakeEmbedder，直接调用 ``build``。
"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

import numpy as np

from etl.build_vectors import MANIFEST_NAME, VECTORS_NAME, build

DIM = 512
TOTAL = 30
BUNDLE_VERSION = "test-2026.11.23"


class FakeEmbedder:
    """按文本字符和生成 512 维单位向量：不同文本必然不同，同文本可复现。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for text in texts:
            seed = sum(text.encode("utf-8")) % 97 + 1
            vec = [float((seed * (i + 1)) % 101) for i in range(DIM)]
            norm = math.sqrt(sum(x * x for x in vec))
            out.append([x / norm for x in vec])
        return out

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]


def _make_bundle(root: Path) -> Path:
    corpus = root / "corpus"
    corpus.mkdir(parents=True)
    lines = []
    for i in range(TOTAL):
        record = {
            "name": f"方剂{i}",
            "function": f"主治证候{i}" if i % 3 else "",  # 每三行空功效，退回名称
            "composition_raw": "甘草",
            "usage": "",
            "source": "test",
            "authority": 0.5,
            "variants": 1,
        }
        lines.append(json.dumps(record, ensure_ascii=False))
    (corpus / "corpus.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")
    (root / "manifest.json").write_text(
        json.dumps({"bundle_version": BUNDLE_VERSION}), encoding="utf-8"
    )
    return root


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_build_with_limit(tmp_path: Path) -> None:
    bundle_dir = _make_bundle(tmp_path / "bundle")
    out_dir = tmp_path / "artifacts"

    manifest = build(
        bundle_dir=bundle_dir,
        out_dir=out_dir,
        limit=20,
        embedder=FakeEmbedder(),
    )

    vectors = np.load(out_dir / VECTORS_NAME)
    assert vectors.shape == (20, DIM)
    assert vectors.dtype == np.float32

    stored = json.loads((out_dir / MANIFEST_NAME).read_text(encoding="utf-8"))
    assert stored == manifest
    assert stored["count"] == 20
    assert stored["dim"] == DIM
    assert stored["bundle_version"] == BUNDLE_VERSION
    assert stored["corpus_sha256"] == _sha256(bundle_dir / "corpus" / "corpus.jsonl")
    assert stored["normalize"] is True
    assert stored["dtype"] == "float32"
