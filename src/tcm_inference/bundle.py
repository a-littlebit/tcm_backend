"""发布包（bundle）加载与完整性校验。

契约见设计文档 §4.2：`manifest.json` 必须列出包内每一个文件，`sha256` 与 `bytes`
都要对得上；`schema_version` 只接受 `tcm_bundle.v1`；包内不允许出现未列出的文件。
"""

import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path

SUPPORTED = {"tcm_bundle.v1"}

REQUIRED = {
    "knowledge/l1_symptoms.json",
    "knowledge/syndromes.json",
    "knowledge/herb_properties.json",
    "knowledge/safety_rules.json",
    "knowledge/colloquial_expansions.json",
    "knowledge/symptom_patterns.json",
    "knowledge/syndrome_function_map.json",
    "knowledge/treatment_lexemes.json",
    "corpus/corpus.jsonl",
}

MANIFEST_NAME = "manifest.json"

# 语料是**向量库的元数据**（向量行序 ↔ 语料行序），不属于知识。
# 发布包里它是离线输入；`bootstrap` 会把它发布到产物目录，之后在线只读产物目录。
# 发布包不再包含 `index/ancient_index.json`：证型级粗排先验已废弃，古籍走在线向量召回。
FORMULAS_NAME = "formulas.jsonl"


def locate_formulas(artifact_dir: str | Path, bundle_root: str | Path | None = None) -> Path | None:
    """语料位置：优先产物目录（在线），回落到发布包（离线/过渡期）。"""
    candidate = Path(artifact_dir) / FORMULAS_NAME
    if candidate.is_file():
        return candidate
    if bundle_root is not None:
        legacy = Path(bundle_root) / "corpus" / "corpus.jsonl"
        if legacy.is_file():
            return legacy
    return None


@dataclass(frozen=True)
class Bundle:
    root: Path
    version: str
    schema: str
    counts: dict
    manifest: dict = field(default_factory=dict)

    def path(self, rel: str) -> Path:
        return self.root / rel


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def load_bundle(root: str | Path) -> Bundle:
    """加载并校验发布包；任一约束不满足抛 ``ValueError``。"""
    root = Path(root).resolve()
    manifest_path = root / MANIFEST_NAME
    if not manifest_path.is_file():
        raise ValueError(f"缺少 manifest: {manifest_path}")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    schema = manifest.get("schema_version")
    if schema not in SUPPORTED:
        raise ValueError(f"不支持的 schema_version: {schema}")

    if not manifest.get("bundle_version"):
        raise ValueError("manifest 缺少 bundle_version")

    entries = manifest.get("files")
    if not isinstance(entries, list) or not entries:
        raise ValueError("manifest.files 缺失或为空")

    listed: dict[str, dict] = {}
    for entry in entries:
        rel = str(entry.get("path", "")).replace("\\", "/")
        if not rel or rel in listed:
            raise ValueError(f"manifest.files 存在空路径或重复路径: {rel!r}")
        listed[rel] = entry

    if missing := REQUIRED - listed.keys():
        raise ValueError(f"manifest 缺少必需文件: {sorted(missing)}")

    present = {
        _rel(p, root)
        for p in root.rglob("*")
        if p.is_file() and _rel(p, root) != MANIFEST_NAME
    }
    if extra := present - listed.keys():
        raise ValueError(f"包内存在未在 manifest 中列出的文件: {sorted(extra)}")

    for rel, entry in listed.items():
        path = root / rel
        if not path.is_file():
            raise ValueError(f"manifest 列出的文件不存在: {rel}")
        if path.stat().st_size != entry.get("bytes"):
            raise ValueError(
                f"bytes 不匹配: {rel}（期望 {entry.get('bytes')}，实际 {path.stat().st_size}）"
            )
        if _sha256(path) != entry.get("sha256"):
            raise ValueError(f"sha256 不匹配: {rel}")

    return Bundle(
        root=root,
        version=str(manifest["bundle_version"]),
        schema=str(schema),
        counts=manifest.get("counts") or {},
        manifest=manifest,
    )
