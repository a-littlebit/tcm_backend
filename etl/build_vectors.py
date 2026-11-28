"""从发布包构建方剂向量：``corpus/corpus.jsonl`` → ``vectors.npy``。

    uv run python -m etl.build_vectors [--limit 20]

文本口径：用 ``function``（功效主治），空则退回 ``name``。两者都空的行跳过并
在计数里体现——空文本会被编码成同一个无意义向量，进了索引只会污染召回。

产物（默认 ``artifacts/``）
-------------------------
- ``vectors.npy``：float32, N×512，与 corpus 行序一致，已 L2 归一化；
- ``vectors.manifest.json``：记录 bundle 版本、语料哈希与编码口径，供运行期
  校验向量与发布包是否同源。
"""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

import numpy as np

from tcm_inference.config import Settings
from tcm_inference.retrieval.embeddings import Embedder
from tcm_inference.retrieval.onnx_embed import OnnxEmbeddings

MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_DIRNAME = "bge-small-zh-v1.5"
VECTORS_NAME = "vectors.npy"
MANIFEST_NAME = "vectors.manifest.json"


def corpus_sha256(path: str | Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _text(record: dict) -> str:
    return str(record.get("function") or "").strip() or str(record.get("name") or "").strip()


def load_texts(corpus_path: str | Path, limit: int | None = None) -> list[str]:
    """按行读取方剂文本；``limit`` 用于快速验证，作用在**有效行**上。"""
    texts: list[str] = []
    with Path(corpus_path).open("r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line:
                continue
            text = _text(json.loads(line))
            if not text:
                continue
            texts.append(text)
            if limit is not None and len(texts) >= limit:
                break
    return texts


def build(
    bundle_dir: str | Path,
    out_dir: str | Path,
    limit: int | None = None,
    embedder: Embedder | None = None,
    model: str = MODEL_NAME,
) -> dict:
    """编码并落盘，返回写出的 manifest。``embedder`` 可注入（测试用）。"""
    bundle_dir = Path(bundle_dir)
    out_dir = Path(out_dir)
    from tcm_inference.bundle import locate_formulas

    corpus_path = locate_formulas(out_dir, bundle_dir)
    if corpus_path is None:
        raise FileNotFoundError("找不到语料：artifacts/formulas.jsonl 与 bundle 内 corpus 都不存在")
    manifest_path = bundle_dir / "manifest.json"
    bundle_version = (
        json.loads(manifest_path.read_text(encoding="utf-8")).get("bundle_version")
        if manifest_path.is_file()
        else None
    )

    texts = load_texts(corpus_path, limit=limit)
    if not texts:
        raise ValueError("语料为空，无法构建向量")

    if embedder is None:
        embedder = OnnxEmbeddings(out_dir / MODEL_DIRNAME)

    vectors = np.asarray(embedder.embed_documents(texts), dtype=np.float32)
    if vectors.ndim != 2 or vectors.shape[0] != len(texts):
        raise ValueError(f"嵌入维度异常: {vectors.shape}，期望 ({len(texts)}, dim)")

    out_dir.mkdir(parents=True, exist_ok=True)
    np.save(out_dir / VECTORS_NAME, vectors)

    manifest = {
        "bundle_version": bundle_version,
        "corpus_sha256": corpus_sha256(corpus_path),
        "model": model,
        "dim": int(vectors.shape[1]),
        "count": int(vectors.shape[0]),
        "dtype": "float32",
        "normalize": True,
    }
    (out_dir / MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8"
    )
    return manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="构建方剂向量产物")
    settings = Settings()
    parser.add_argument("--bundle", default=settings.bundle_dir, help="发布包根目录")
    parser.add_argument("--out", default=settings.artifact_dir, help="产物目录")
    parser.add_argument("--model", default=None, help="ONNX 模型或导出目录")
    parser.add_argument("--limit", type=int, default=None, help="只编码前 N 条，便于验证")
    args = parser.parse_args()

    model_path = Path(args.model) if args.model else Path(args.out) / MODEL_DIRNAME
    manifest = build(
        bundle_dir=args.bundle,
        out_dir=args.out,
        limit=args.limit,
        embedder=OnnxEmbeddings(model_path),
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
