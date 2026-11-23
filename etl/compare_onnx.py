"""ONNX 导出与 sentence-transformers 的一致性校验（用 py310 跑）。

    PYTHONPATH=src /d/workspace/env/miniconda3/envs/py310/python.exe -m etl.compare_onnx

同一个模型两条路径：sentence-transformers（torch）作为基准，ONNX 作为产物。
导出若改动了 pooling 或归一化，余弦会立刻掉下来，因此门限取 0.999。
"""

from __future__ import annotations

import argparse
from pathlib import Path

import numpy as np

from tcm_inference.retrieval.onnx_embed import OnnxEmbeddings

MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_DIRNAME = "bge-small-zh-v1.5"
THRESHOLD = 0.999

SAMPLES = [
    "胃脘痞满，食后加重",
    "胃脘隐痛，喜温喜按",
    "口苦口干，大便干结",
    "恶心呕吐，食欲不振",
    "大便溏薄，倦怠乏力",
]


def main() -> None:
    parser = argparse.ArgumentParser(description="ONNX 与 torch 向量一致性校验")
    parser.add_argument("--model-dir", default=None, help="ONNX 导出目录")
    parser.add_argument("--out", default="./artifacts", help="产物根目录")
    args = parser.parse_args()

    model_dir = Path(args.model_dir) if args.model_dir else Path(args.out) / MODEL_DIRNAME
    onnx = OnnxEmbeddings(model_dir)
    onnx_vectors = np.asarray(onnx.embed_documents(SAMPLES), dtype=np.float32)

    from sentence_transformers import SentenceTransformer

    torch_model = SentenceTransformer(MODEL_NAME)
    torch_vectors = torch_model.encode(
        SAMPLES, normalize_embeddings=True, convert_to_numpy=True
    ).astype(np.float32)

    cos = np.sum(onnx_vectors * torch_vectors, axis=1)
    print(f"samples={len(SAMPLES)} threshold={THRESHOLD}")
    for text, value in zip(SAMPLES, cos):
        print(f"  cosine={value:.8f}  {text}")
    minimum = float(cos.min())
    print(f"min_cosine={minimum:.8f}")

    if minimum < THRESHOLD:
        print(f"FAILED: 最小余弦 {minimum:.8f} < {THRESHOLD}")
        raise SystemExit(1)
    print("compare ok")


if __name__ == "__main__":
    main()
