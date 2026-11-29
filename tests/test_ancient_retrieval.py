"""古籍检索：只有在线语义召回一路。

两段：
- 极小数据的纯逻辑测试：语料/向量现造，验证去重、top15 截断、版本不一致与
  嵌入器异常时的降级，**不依赖**发布包，必须常跑；
- 真实数据测试：读 ``TCM_BUNDLE_DIR`` / ``TCM_ARTIFACT_DIR``，未设置则跳过。

证型级离线索引已废弃，``mapped`` 恒为空；这里锁的是「没有索引也能正常工作」。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pytest

from tcm_inference.bundle import load_bundle
from tcm_inference.retrieval.ancient import AncientRetriever

DIM = 20
CORPUS_NAMES = [f"语-{i:02d}" for i in range(DIM)]

BUNDLE_DIR = os.environ.get("TCM_BUNDLE_DIR")
ARTIFACT_DIR = os.environ.get("TCM_ARTIFACT_DIR")
real_data = pytest.mark.skipif(
    not (BUNDLE_DIR and ARTIFACT_DIR),
    reason="未设置 TCM_BUNDLE_DIR/TCM_ARTIFACT_DIR，跳过真实数据测试",
)


class FixedEmbedder:
    """所有查询都返回同一条单位向量，语义排名由向量点积决定。"""

    def __init__(self, vector: list[float]) -> None:
        self.vector = vector
        self.calls: list[str] = []

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self.vector for _ in texts]

    def embed_query(self, text: str) -> list[float]:
        self.calls.append(text)
        return self.vector


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _build_tiny(
    tmp_path: Path, *, vector_version: str = "tiny", corpus_sha: str | None = None
) -> tuple[Path, Path]:
    """造一个最小发布包 + 产物：20 行语料、20×20 单位向量。"""
    root = tmp_path / "bundle"
    (root / "corpus").mkdir(parents=True)
    names = list(CORPUS_NAMES)
    corpus_path = root / "corpus" / "corpus.jsonl"
    corpus_path.write_text(
        "\n".join(
            json.dumps(
                {
                    "name": name,
                    "function": f"功效-{name}",
                    "composition_raw": "甘草",
                    "usage": "水煎服",
                    "source": "《测试》",
                    "authority": 0.5,
                    "variants": 1,
                },
                ensure_ascii=False,
            )
            for name in names
        )
        + "\n",
        encoding="utf-8",
    )

    (root / "manifest.json").write_text(
        json.dumps({
            "schema_version": "tcm_bundle.v1",
            "bundle_version": "tiny",
            "files": [{"path": "corpus/corpus.jsonl", "sha256": _sha256(corpus_path)}],
        }),
        encoding="utf-8",
    )

    art = tmp_path / "artifacts"
    art.mkdir()
    np.save(art / "vectors.npy", np.eye(DIM, dtype=np.float32))
    (art / "vectors.manifest.json").write_text(
        json.dumps({
            "bundle_version": vector_version,
            "corpus_sha256": corpus_sha or _sha256(corpus_path),
            "dim": DIM,
            "count": DIM,
            "normalize": True,
        }),
        encoding="utf-8",
    )
    return root, art


def _descending_query() -> list[float]:
    raw = np.asarray([1.0 - i * 0.01 for i in range(DIM)], dtype=np.float32)
    return (raw / np.linalg.norm(raw)).tolist()


def test_semantic_only_fills_merged_limit(tmp_path: Path) -> None:
    """没有索引：语义 20 条，merged 截到 15，按名去重且全为 semantic。"""
    root, art = _build_tiny(tmp_path)
    retriever = AncientRetriever(root, art, embedder=FixedEmbedder(_descending_query()))

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="胃脘灼热反酸")

    assert evidence.status == "ok"
    assert evidence.mapped == ()          # 离线索引已废弃
    assert len(evidence.semantic) == 20
    names = [hit.name for hit in evidence.merged]
    assert len(names) == 15
    assert len(set(names)) == 15
    assert names == CORPUS_NAMES[:15]     # 向量按降序排，语料顺序即得分顺序
    assert all(hit.origin == "semantic" for hit in evidence.merged)
    assert any("语义补位 15 条" in note for note in evidence.notes)


def test_empty_query_skips_embedder(tmp_path: Path) -> None:
    root, art = _build_tiny(tmp_path)
    embedder = FixedEmbedder(_descending_query())
    retriever = AncientRetriever(root, art, embedder=embedder)

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="  ")

    assert evidence.status == "unavailable"   # 没有索引也没有查询：无佐证可给
    assert evidence.mapped == () and evidence.semantic == ()
    assert evidence.merged == ()
    assert embedder.calls == []


def test_corpus_hash_mismatch_fails_without_mixing(tmp_path: Path) -> None:
    """同源判据看语料哈希：哈希对不上说明向量与语料不是一套，整体失败。"""
    root, art = _build_tiny(tmp_path, corpus_sha="0" * 64)
    retriever = AncientRetriever(root, art, embedder=FixedEmbedder(_descending_query()))

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="胃脘灼热反酸")

    assert evidence.status == "failed"
    assert evidence.mapped == ()
    assert evidence.semantic == ()
    assert evidence.merged == ()
    assert any("corpus_sha256" in note for note in evidence.notes)


class BoomEmbedder(FixedEmbedder):
    def embed_query(self, text: str) -> list[float]:
        raise RuntimeError("模型炸了")


def test_embedder_error_does_not_raise(tmp_path: Path) -> None:
    root, art = _build_tiny(tmp_path)
    retriever = AncientRetriever(root, art, embedder=BoomEmbedder(_descending_query()))

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="胃脘灼热反酸")

    assert evidence.status == "failed"
    assert evidence.merged == ()
    assert any("RuntimeError" in note for note in evidence.notes)


def test_retrieve_signature_only_takes_syndrome_and_query() -> None:
    """判定退役后，检索只吃 syndrome_id 与 query_text。"""
    import inspect

    params = set(inspect.signature(AncientRetriever.retrieve).parameters)
    assert params == {"self", "syndrome_id", "query_text"}


# -- 真实数据 ------------------------------------------------------------


@pytest.fixture(scope="module")
def ancient_retriever() -> AncientRetriever:
    assert BUNDLE_DIR and ARTIFACT_DIR
    model_dir = Path(ARTIFACT_DIR) / "bge-small-zh-v1.5"
    if not model_dir.is_dir():
        pytest.skip(f"缺少 ONNX 模型目录: {model_dir}")
    from tcm_inference.retrieval.onnx_embed import OnnxEmbeddings

    bundle = load_bundle(BUNDLE_DIR)
    return AncientRetriever(bundle, ARTIFACT_DIR, embedder=OnnxEmbeddings(model_dir))


@real_data
def test_real_semantic_matches_corpus(ancient_retriever: AncientRetriever) -> None:
    evidence = ancient_retriever.retrieve(
        syndrome_id="S-01", query_text="胃脘灼热反酸"
    )

    assert evidence.status == "ok"
    assert 0 < len(evidence.semantic) <= 20
    from tcm_inference.bundle import locate_formulas

    path = locate_formulas(ARTIFACT_DIR, BUNDLE_DIR)
    assert path is not None
    corpus_names = {
        json.loads(line)["name"]
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    }
    assert {hit.name for hit in evidence.semantic} <= corpus_names
    assert all(hit.origin == "semantic" for hit in evidence.semantic)


@real_data
def test_real_merged_unique_and_capped(ancient_retriever: AncientRetriever) -> None:
    evidence = ancient_retriever.retrieve(
        syndrome_id="S-01", query_text="胃脘灼热反酸"
    )

    names = [hit.name for hit in evidence.merged]
    assert evidence.status == "ok"
    assert len(names) == len(set(names))
    assert len(names) <= 15
