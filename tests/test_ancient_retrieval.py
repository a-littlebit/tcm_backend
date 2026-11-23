"""古籍检索（Task 13a）。

两段：
- 极小数据的纯逻辑测试：索引/语料/向量都现造，验证去重优先级、top15 截断与
  版本不一致时的失败，**不依赖**发布包，必须常跑；
- 真实数据测试：读 ``TCM_BUNDLE_DIR`` / ``TCM_ARTIFACT_DIR``，未设置则跳过。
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
INDEX_NAMES = [f"索-{i:02d}" for i in range(10)]
SEMANTIC_NAMES = [f"语-{i:02d}" for i in range(10, 20)]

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
    tmp_path: Path, *, vector_version: str = "tiny", index_count: int = 10
) -> tuple[Path, Path]:
    """造一个最小发布包 + 产物：``index_count`` 条索引候选、20 行语料、20×20 单位向量。"""
    assert 0 < index_count <= DIM
    root = tmp_path / "bundle"
    (root / "corpus").mkdir(parents=True)
    (root / "index").mkdir()

    index_names = [f"索-{i:02d}" for i in range(index_count)]
    names = index_names + [f"语-{i:02d}" for i in range(index_count, DIM)]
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

    index = {
        "version": 1.0,
        "syndromes": {
            "S-01": {
                "name": "寒热错杂证",
                "candidates": [
                    {
                        "name": name,
                        "composition": ["甘草"],
                        "source": "《测试》",
                        "usage": "水煎服",
                        "authority": 0.5,
                        "function": f"功效-{name}",
                        "scores": {"sem": 0.8, "lex": 0.5, "comp": 0.25, "auth": 0.5},
                        "total": 0.9 - i * 0.01,
                        "strong": i < 3,
                        "reasons": [f"第{i}条理由"],
                    }
                    for i, name in enumerate(index_names)
                ],
            }
        },
    }
    (root / "index" / "ancient_index.json").write_text(
        json.dumps(index, ensure_ascii=False), encoding="utf-8"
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
            "corpus_sha256": _sha256(corpus_path),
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


def test_merge_dedupes_index_first_and_truncates(tmp_path: Path) -> None:
    root, art = _build_tiny(tmp_path)
    retriever = AncientRetriever(root, art, embedder=FixedEmbedder(_descending_query()))

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="胃脘灼热反酸")

    assert evidence.status == "ok"
    assert len(evidence.mapped) == 10
    assert len(evidence.semantic) == 20

    names = [hit.name for hit in evidence.merged]
    assert len(names) == 13
    assert len(set(names)) == 13
    # 索引 10 条全保留，语义最多补 3 条新方
    assert names == INDEX_NAMES + SEMANTIC_NAMES[:3]
    assert any("语义补位 3 条" in note for note in evidence.notes)

    by_name = {hit.name: hit for hit in evidence.merged}
    assert by_name["索-00"].origin == "index"
    assert by_name["索-00"].score == pytest.approx(0.9)
    assert by_name["索-00"].scores["sem"] == pytest.approx(0.8)
    assert by_name["索-00"].reasons == ("第0条理由",)
    assert by_name["语-10"].origin == "semantic"


def test_semantic_new_formulas_fill_at_most_three(tmp_path: Path) -> None:
    """索引满 15 条时，merged 只取前 12 + 语义新方 ≤3，语义新方必须能进。"""
    root, art = _build_tiny(tmp_path, index_count=15)
    retriever = AncientRetriever(root, art, embedder=FixedEmbedder(_descending_query()))

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="胃脘灼热反酸")

    assert evidence.status == "ok"
    assert len(evidence.mapped) == 15
    assert len(evidence.semantic) == 20

    expected = [f"索-{i:02d}" for i in range(12)] + [
        f"语-{i:02d}" for i in range(15, 18)
    ]
    assert [hit.name for hit in evidence.merged] == expected
    assert [hit.origin for hit in evidence.merged[12:]] == ["semantic"] * 3
    assert any("语义补位 3 条" in note for note in evidence.notes)


def test_empty_query_keeps_index_and_status(tmp_path: Path) -> None:
    root, art = _build_tiny(tmp_path)
    embedder = FixedEmbedder(_descending_query())
    retriever = AncientRetriever(root, art, embedder=embedder)

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="  ")

    assert evidence.status == "ok"
    assert len(evidence.mapped) == 10
    assert evidence.semantic == ()
    assert len(evidence.merged) == 10
    assert embedder.calls == []


def test_vector_version_mismatch_fails_without_mixing(tmp_path: Path) -> None:
    root, art = _build_tiny(tmp_path, vector_version="other")
    retriever = AncientRetriever(root, art, embedder=FixedEmbedder(_descending_query()))

    evidence = retriever.retrieve(syndrome_id="S-01", query_text="胃脘灼热反酸")

    assert evidence.status == "failed"
    assert evidence.mapped == ()
    assert evidence.semantic == ()
    assert evidence.merged == ()
    assert any("bundle_version" in note for note in evidence.notes)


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
def test_real_mapped_contains_anchor(ancient_retriever: AncientRetriever) -> None:
    evidence = ancient_retriever.retrieve(syndrome_id="S-01")

    assert evidence.status == "ok"
    assert 0 < len(evidence.mapped) <= 15
    assert "半夏泻心汤" in [hit.name for hit in evidence.mapped]
    assert all(hit.origin == "index" for hit in evidence.mapped)


@real_data
def test_real_semantic_matches_corpus(ancient_retriever: AncientRetriever) -> None:
    evidence = ancient_retriever.retrieve(
        syndrome_id="S-01", query_text="胃脘灼热反酸"
    )

    assert evidence.status == "ok"
    assert 0 < len(evidence.semantic) <= 20
    corpus_names = {
        json.loads(line)["name"]
        for line in (Path(BUNDLE_DIR) / "corpus" / "corpus.jsonl")
        .read_text(encoding="utf-8")
        .splitlines()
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
