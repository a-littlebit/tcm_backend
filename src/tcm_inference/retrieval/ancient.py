"""古籍检索：离线索引候选 + 在线语义召回（Task 13a，不涉及 LLM）。

两路证据
--------
- **mapped**：发布包 ``index/ancient_index.json`` 已按证型算好的候选，取前
  12 条。它们是离线用功效语义、字面、组成与权威度融合排序的结果，可离线
  审计，也因此**优先**于在线召回。
- **semantic**：用注入的 :class:`~tcm_inference.retrieval.embeddings.Embedder`
  把 ``query_text`` 编码，与 ``artifacts/vectors.npy``（已 L2 归一）做点积取
  top20，再按行序映射回 ``corpus/corpus.jsonl``。

合并按方名去重、索引优先：同一首方在 index 里已有完整评分与理由，语义路只
负责补索引漏掉的新方，且**最多补 3 条**（总量仍 ≤15），不做加权融合——两路
分数口径不同，融合没有可比性。补位条数写进 ``notes``，便于审计。

失败策略
--------
古籍是佐证，绝不伪造、也不静默混用不同版本的数据：向量清单的
``bundle_version`` / ``corpus_sha256`` 与发布包对不上时整体 ``failed``，
``notes`` 写明原因，由调用方决定是否降级展示。缺少嵌入器或向量产物只是
"没有语义路"，索引候选仍然有效。
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable

import numpy as np
from pydantic import BaseModel, ConfigDict, Field

INDEX_REL = "index/ancient_index.json"
CORPUS_REL = "corpus/corpus.jsonl"
VECTORS_NAME = "vectors.npy"
VECTORS_MANIFEST_NAME = "vectors.manifest.json"

# 索引候选读入上限（也用于语义去重时判断「是否已在索引里」）
MAPPED_LIMIT = 15
# merged 中索引部分的上限，其余名额留给语义新方
MERGED_INDEX = 12
SEMANTIC_LIMIT = 20
SEMANTIC_FILL = 3
MERGED_LIMIT = 15


class AncientHit(BaseModel):
    """一条古籍佐证。``origin`` 标明来自离线索引还是在线向量召回。"""

    model_config = ConfigDict(frozen=True)

    name: str
    source: str = ""
    function: str = ""
    score: float = 0.0
    strong: bool = False
    reasons: tuple[str, ...] = ()
    composition: tuple[str, ...] = ()
    usage: str = ""
    authority: float = 0.0
    origin: str = "index"
    # 索引原有的分项评分（sem/lex/comp/auth/evidence）；语义路为空。
    scores: dict[str, float] = Field(default_factory=dict)


class AncientEvidence(BaseModel):
    """一次古籍检索的三份视图与状态。

    ``verdicts`` 由 ``steps.ancient`` 在注入 LLM 后写入，元素为
    ``(方名, Verdict)``；检索本身不产生判定，保持为空。
    """

    model_config = ConfigDict(frozen=True)

    mapped: tuple[AncientHit, ...] = ()
    semantic: tuple[AncientHit, ...] = ()
    merged: tuple[AncientHit, ...] = ()
    verdicts: tuple[tuple[str, Any], ...] = ()
    status: str = "ok"
    notes: tuple[str, ...] = ()


def _merge(
    mapped: Iterable[AncientHit], semantic: Iterable[AncientHit]
) -> tuple[tuple[AncientHit, ...], int]:
    """按方名去重、索引优先；索引取前 12，语义只补新方且最多 3 条。

    返回 ``(merged, 语义补位条数)``。去重集合用**全部索引候选**而不是仅前
    12 条：索引第 13 名以后即使被语义路召回，也不是「新方」，不应冒领补位。
    """
    mapped = list(mapped)
    seen: set[str] = set()
    out: list[AncientHit] = []
    for hit in mapped:
        key = hit.name.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        if len(out) < MERGED_INDEX:
            out.append(hit)

    filled = 0
    for hit in semantic:
        if filled >= SEMANTIC_FILL or len(out) >= MERGED_LIMIT:
            break
        key = hit.name.strip()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(hit)
        filled += 1
    return tuple(out), filled


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class AncientRetriever:
    """``steps.ancient`` 的注入对象：``retrieve(...)`` 从不向上抛异常。"""

    def __init__(
        self,
        bundle: Any,
        artifact_dir: str | Path,
        embedder: Any = None,
    ) -> None:
        """``bundle`` 可传 :class:`~tcm_inference.bundle.Bundle`，也可传包根目录。"""
        self._bundle = bundle
        self.artifact_dir = Path(artifact_dir)
        self.embedder = embedder

        self._root: Path | None = None
        self._version: str | None = None
        self._manifest_files: dict[str, str] = {}

        self._index: dict | None = None
        self._vectors: np.ndarray | None = None
        self._names: list[str] | None = None
        self._offsets: list[int] | None = None

        self._loaded = False
        self._failure: str | None = None
        self._notes: list[str] = []

    # -- 懒加载 ---------------------------------------------------------

    def _resolve_bundle(self) -> None:
        if isinstance(self._bundle, (str, Path)):
            self._root = Path(self._bundle).resolve()
            manifest_path = self._root / "manifest.json"
            if manifest_path.is_file():
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                version = manifest.get("bundle_version")
                self._version = str(version) if version else None
                for entry in manifest.get("files") or ():
                    rel = str(entry.get("path", "")).replace("\\", "/")
                    if rel and entry.get("sha256"):
                        self._manifest_files[rel] = str(entry["sha256"])
            return

        self._root = Path(self._bundle.root).resolve()
        self._version = str(self._bundle.version)
        for entry in (getattr(self._bundle, "manifest", None) or {}).get("files") or ():
            rel = str(entry.get("path", "")).replace("\\", "/")
            if rel and entry.get("sha256"):
                self._manifest_files[rel] = str(entry["sha256"])

    def _ensure_loaded(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            self._resolve_bundle()
            assert self._root is not None
            index_path = self._root / INDEX_REL
            index = json.loads(index_path.read_text(encoding="utf-8"))
            if not isinstance(index.get("syndromes"), dict):
                raise ValueError("索引缺少 syndromes 映射")
            self._index = index
        except Exception as exc:  # 索引是 mapped 的唯一来源，坏了就整体失败
            self._failure = f"古籍索引不可用：{type(exc).__name__}: {exc}"

    # -- 视图 -----------------------------------------------------------

    def _mapped(self, syndrome_id: str) -> tuple[AncientHit, ...]:
        assert self._index is not None
        block = self._index["syndromes"].get(syndrome_id)
        if not isinstance(block, dict):
            self._notes.append(f"索引无证型 {syndrome_id!r}")
            return ()
        hits: list[AncientHit] = []
        for cand in (block.get("candidates") or ())[:MAPPED_LIMIT]:
            if not isinstance(cand, dict) or not cand.get("name"):
                continue
            hits.append(AncientHit(
                name=str(cand["name"]),
                source=str(cand.get("source") or ""),
                function=str(cand.get("function") or ""),
                score=float(cand.get("total") or 0.0),
                strong=bool(cand.get("strong", False)),
                reasons=tuple(str(r) for r in cand.get("reasons") or ()),
                composition=tuple(str(x) for x in cand.get("composition") or ()),
                usage=str(cand.get("usage") or ""),
                authority=float(cand.get("authority") or 0.0),
                origin="index",
                scores={
                    str(k): float(v)
                    for k, v in (cand.get("scores") or {}).items()
                    if isinstance(v, (int, float))
                },
            ))
        return tuple(hits)

    def _semantic(self, query_text: str) -> tuple[AncientHit, ...]:
        text = (query_text or "").strip()
        if not text:
            self._notes.append("query_text 为空，跳过语义召回")
            return ()
        if self.embedder is None:
            self._notes.append("未注入嵌入器，跳过语义召回")
            return ()
        if not self._ensure_vectors():
            return ()

        assert self._vectors is not None
        query = np.asarray(self.embedder.embed_query(text), dtype=np.float32)
        if query.ndim != 1 or query.shape[0] != self._vectors.shape[1]:
            self._failure = (
                f"查询向量维度 {query.shape} 与向量产物 {self._vectors.shape} 不一致"
            )
            return ()
        norm = float(np.linalg.norm(query))
        if norm <= 1e-12:
            self._notes.append("查询向量为零，跳过语义召回")
            return ()
        sims = self._vectors @ (query / norm)

        top = np.argsort(-sims)[:SEMANTIC_LIMIT]
        hits: list[AncientHit] = []
        for row in top:
            record = self._record(int(row))
            if record is None or not record.get("name"):
                continue
            raw = str(record.get("composition_raw") or "").strip()
            score = float(sims[int(row)])
            hits.append(AncientHit(
                name=str(record["name"]),
                source=str(record.get("source") or ""),
                function=str(record.get("function") or ""),
                score=score,
                strong=False,
                reasons=(f"功效向量相似度 {score:.4f}",),
                composition=(raw,) if raw else (),
                usage=str(record.get("usage") or ""),
                authority=float(record.get("authority") or 0.0),
                origin="semantic",
            ))
        return tuple(hits)

    # -- 向量与语料 -----------------------------------------------------

    def _corpus_sha(self) -> str | None:
        assert self._root is not None
        listed = self._manifest_files.get(CORPUS_REL)
        if listed:
            return listed
        path = self._root / CORPUS_REL
        return _sha256(path) if path.is_file() else None

    def _ensure_vectors(self) -> bool:
        """校验产物同源后按需加载；不满足时只关掉语义路或整体失败。"""
        if self._vectors is not None:
            return True

        manifest_path = self.artifact_dir / VECTORS_MANIFEST_NAME
        vectors_path = self.artifact_dir / VECTORS_NAME
        if not manifest_path.is_file() or not vectors_path.is_file():
            self._notes.append("缺少向量产物，跳过语义召回")
            return False

        try:
            meta = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception as exc:
            self._failure = f"向量清单不可读：{type(exc).__name__}: {exc}"
            return False

        if self._version is not None and str(meta.get("bundle_version")) != self._version:
            self._failure = (
                f"向量产物的 bundle_version={meta.get('bundle_version')!r} "
                f"与发布包 {self._version!r} 不一致"
            )
            return False

        expected = self._corpus_sha()
        if expected and str(meta.get("corpus_sha256")) != expected:
            self._failure = (
                f"向量产物的 corpus_sha256={meta.get('corpus_sha256')!r} "
                f"与语料 {expected!r} 不一致"
            )
            return False

        try:
            self._load_corpus()
            vectors = np.load(vectors_path, mmap_mode="r")
        except Exception as exc:
            self._failure = f"向量产物不可读：{type(exc).__name__}: {exc}"
            return False

        assert self._names is not None
        if vectors.ndim != 2 or vectors.shape[0] != len(self._names):
            self._failure = (
                f"向量行数 {vectors.shape} 与语料行数 {len(self._names)} 不一致"
            )
            return False

        self._vectors = vectors
        return True

    def _load_corpus(self) -> None:
        """一次扫描记下每行的名称与字节偏移；命中行再按偏移解析，省内存。"""
        if self._names is not None:
            return
        assert self._root is not None
        names: list[str] = []
        offsets: list[int] = []
        offset = 0
        with (self._root / CORPUS_REL).open("rb") as f:
            for line in f:
                if line.strip():
                    names.append(str(json.loads(line).get("name") or ""))
                    offsets.append(offset)
                offset += len(line)
        self._names, self._offsets = names, offsets

    def _record(self, row: int) -> dict | None:
        assert self._names is not None and self._offsets is not None
        if not 0 <= row < len(self._offsets):
            return None
        assert self._root is not None
        with (self._root / CORPUS_REL).open("rb") as f:
            f.seek(self._offsets[row])
            return json.loads(f.readline())

    # -- 入口 -----------------------------------------------------------

    def retrieve(
        self,
        *,
        syndrome_id: str = "",
        syndrome_name: str = "",
        formula_names: Iterable[str] = (),
        active_atoms: Iterable[str] = frozenset(),
        query_text: str = "",
    ) -> AncientEvidence:
        """按 ``steps.ancient`` 的注入契约检索，任何异常都落到 ``status``/``notes``。

        ``formula_names`` / ``active_atoms`` 暂不参与排序：索引已按证型算好候选，
        语义路只看 ``query_text``。保留参数是为了下一步做方剂级佐证时不再改签名。
        """
        del syndrome_name, formula_names, active_atoms

        self._notes = []
        self._ensure_loaded()
        if self._failure:
            return AncientEvidence(status="failed", notes=(self._failure, *self._notes))

        mapped: tuple[AncientHit, ...] = ()
        semantic: tuple[AncientHit, ...] = ()
        try:
            mapped = self._mapped(syndrome_id)
            if not self._failure:
                semantic = self._semantic(query_text)
        except Exception as exc:  # 含嵌入器运行失败：宁可没有佐证，也不向上抛
            self._failure = f"古籍检索异常：{type(exc).__name__}: {exc}"
            mapped, semantic = (), ()

        notes = (*self._notes, *((self._failure,) if self._failure else ()))
        if self._failure:
            return AncientEvidence(status="failed", notes=notes)

        merged, filled = _merge(mapped, semantic)
        notes = (*notes, f"语义补位 {filled} 条")
        return AncientEvidence(
            mapped=mapped,
            semantic=semantic,
            merged=merged,
            status="ok" if merged else "unavailable",
            notes=notes,
        )
