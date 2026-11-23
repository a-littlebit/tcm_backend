import hashlib
import json
from pathlib import Path

import pytest

from tcm_inference.bundle import REQUIRED, load_bundle

BUNDLE_VERSION = "2026.11.23.1"


def _make_bundle(root: Path) -> Path:
    """造一个覆盖 REQUIRED 全部 10 个文件的最小发布包，并写出 manifest。"""
    bodies = {rel: '{"stub": true}\n' for rel in REQUIRED}
    bodies["corpus/corpus.jsonl"] = '{"id": "d1", "text": "stub"}\n'
    bodies["index/ancient_index.json"] = '{"version": "stub"}\n'

    files = []
    for rel in sorted(REQUIRED):
        path = root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(bodies[rel], encoding="utf-8")
        raw = path.read_bytes()
        files.append(
            {"path": rel, "bytes": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}
        )

    (root / "manifest.json").write_text(
        json.dumps(
            {
                "schema_version": "tcm_bundle.v1",
                "bundle_version": BUNDLE_VERSION,
                "created_at": "2026-11-23T15:40:00+08:00",
                "counts": {"atoms": 1, "syndromes": 1},
                "files": files,
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return root


def test_load_ok(tmp_path):
    _make_bundle(tmp_path)
    bundle = load_bundle(tmp_path)
    assert bundle.version == BUNDLE_VERSION
    assert bundle.schema == "tcm_bundle.v1"
    assert bundle.counts["atoms"] == 1
    assert len(bundle.manifest["files"]) == len(REQUIRED)


def test_tamper_rejected(tmp_path):
    _make_bundle(tmp_path)
    target = tmp_path / "corpus" / "corpus.jsonl"
    original = target.read_bytes()
    target.write_bytes(bytes([original[0]^0xFF]) + original[1:])
    with pytest.raises(ValueError, match="sha256"):
        load_bundle(tmp_path)


def test_missing_required_rejected(tmp_path):
    _make_bundle(tmp_path)
    manifest_path = tmp_path / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"] = [
        f for f in manifest["files"] if f["path"] != "knowledge/safety_rules.json"
    ]
    (tmp_path / "knowledge" / "safety_rules.json").unlink()
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with pytest.raises(ValueError, match="缺少必需文件"):
        load_bundle(tmp_path)


def test_extra_file_rejected(tmp_path):
    _make_bundle(tmp_path)
    (tmp_path / "knowledge" / "smuggled.json").write_text("{}", encoding="utf-8")
    with pytest.raises(ValueError, match="未在 manifest 中列出"):
        load_bundle(tmp_path)
