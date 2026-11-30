"""舌象契约 -> Evidence 的链路测试。

前半段纯内存：不依赖发布包 / Neo4j，锁定三态与版本拒绝。
最后一条用 CLI 跑一次 ``--tongue-json``，缺发布包、向量或 Neo4j 时跳过，
保证测试在无外部服务的机器上仍可运行。
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tcm_inference.contracts import ContractError, load_tongue_payload

DEFAULT_BUNDLE = Path("../../tcm_experiments/dist/bundle-2026.11.23.1")


def _payload(**overrides) -> dict:
    payload = {
        "schema_version": "tongue_atoms.v1",
        "atoms": [
            {"atom_id": "L1-T002", "name": "舌淡", "confidence": 0.81},
            {"atom_id": "L1-T014", "name": "苔黄", "confidence": 0.66},
        ],
        "status": {
            "L1-T002": "present",
            "L1-T014": "absent",
            "L1-T004": "not_assessed",
        },
        "quality": {"level": "ok", "issues": []},
        "model_versions": {"axes": "v17_tdx", "shape": "v24_shape_only"},
        "elapsed_ms": 12.0,
    }
    payload.update(overrides)
    return payload


def test_present_produces_evidence_and_passes_through_fields() -> None:
    evidence = load_tongue_payload(_payload())

    assert [e.atom_id for e in evidence] == ["L1-T002"]
    ev = evidence[0]
    assert ev.source == "tongue_model"
    assert ev.confidence == pytest.approx(0.81)
    assert ev.model_version == "v17_tdx"


def test_absent_does_not_produce_evidence() -> None:
    evidence = load_tongue_payload(_payload())
    assert all(e.atom_id != "L1-T014" for e in evidence)


def test_not_assessed_does_not_produce_evidence() -> None:
    evidence = load_tongue_payload(_payload())
    assert all(e.atom_id != "L1-T004" for e in evidence)


def test_source_is_supplied_by_caller() -> None:
    evidence = load_tongue_payload(_payload(), source="doctor")
    assert evidence[0].source == "doctor"


def test_schema_version_mismatch_is_rejected() -> None:
    with pytest.raises(ContractError):
        load_tongue_payload(_payload(schema_version="tongue_atoms.v2"))


def test_illegal_status_value_is_rejected() -> None:
    bad = _payload(status={"L1-T002": "maybe"})
    with pytest.raises(ContractError):
        load_tongue_payload(bad)


def test_path_input_is_supported(tmp_path: Path) -> None:
    path = tmp_path / "tongue.json"
    path.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")

    assert [e.atom_id for e in load_tongue_payload(path)] == ["L1-T002"]


# ---- CLI 端到端（真实发布包 + 向量 + Neo4j） ----


def _bundle_dir() -> Path:
    for candidate in (
        os.environ.get("TCM_BUNDLE_DIR"),
        DEFAULT_BUNDLE,
        Path(__file__).resolve().parents[1] / "bundle",
    ):
        if candidate and Path(candidate).is_dir():
            return Path(candidate)
    pytest.skip("发布包不存在，跳过 CLI 端到端")


def _artifact_dir() -> Path:
    path = Path(
        os.environ.get(
            "TCM_ARTIFACT_DIR", str(Path(__file__).resolve().parents[1] / "artifacts")
        )
    )
    if not (path / "vectors.npy").is_file():
        pytest.skip(f"缺少向量产物：{path}")
    return path


def _neo4j_password() -> str:
    return os.environ.get("TCM_NEO4J_PASSWORD") or os.environ.get("NEO4J_PASSWORD") or ""


def _neo4j_ready() -> bool:
    from neo4j import GraphDatabase

    uri = os.environ.get("TCM_NEO4J_URI", "bolt://localhost:7687")
    user = os.environ.get("TCM_NEO4J_USER", "neo4j")
    password = _neo4j_password()
    if not password:
        return False
    driver = GraphDatabase.driver(uri, auth=(user, password))
    try:
        with driver.session() as session:
            session.run("RETURN 1 AS ok").consume()
        return True
    except Exception:
        return False
    finally:
        driver.close()


def test_cli_accepts_tongue_json_end_to_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bundle = _bundle_dir()
    artifacts = _artifact_dir()
    if not _neo4j_ready():
        pytest.skip("Neo4j 不可达，跳过 CLI 端到端")

    monkeypatch.setenv("TCM_BUNDLE_DIR", str(bundle))
    monkeypatch.setenv("TCM_ARTIFACT_DIR", str(artifacts))
    monkeypatch.setenv("TCM_NEO4J_PASSWORD", _neo4j_password())

    payload_path = tmp_path / "tongue.json"
    payload_path.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")

    from tcm_inference import cli

    code = cli.main(["diagnose", "--tongue-json", str(payload_path), "--json"])

    assert code == 0
    out = json.loads(capsys.readouterr().out)
    assert "舌淡" in out["evidence"]
    assert out["bundle_version"]
