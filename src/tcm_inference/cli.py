"""运维与调试入口：``bootstrap`` 初始化、``diagnose`` 单句诊断、``version``。

    uv run python -m tcm_inference.cli bootstrap
    uv run python -m tcm_inference.cli diagnose --text "胃脘隐痛，喜温喜按" [--json] [--llm]
    uv run python -m tcm_inference.cli diagnose --tongue-json payload.json [--json]
    uv run python -m tcm_inference.cli version

``bootstrap`` 是幂等的：图中 ``bundle_version`` 与发布包一致就跳过导入；向量
清单的 ``bundle_version`` 与 ``corpus_sha256`` 都对得上就跳过重建；最后跑
``etl.verify`` 对账。第二次执行应显示全部 skip。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
from pathlib import Path

from neo4j import GraphDatabase

from .bundle import FORMULAS_NAME, MANIFEST_NAME, Bundle, load_bundle, locate_formulas
from .config import Settings
from .domain.result import DiagnosisSnapshot
from .domain.state import InferenceState
from .service import InferenceService
from .steps.base import FollowupRequest, Result, StepNotReady

VECTORS_NAME = "vectors.npy"
VECTORS_MANIFEST_NAME = "vectors.manifest.json"
MODEL_DIRNAME = "bge-small-zh-v1.5"

STATE_SCHEMA = str(InferenceState.model_fields["schema_version"].default)

BUNDLE_HINT = (
    "请先运行原型 etl/export_bundle.py 导出发布包，并设置 TCM_BUNDLE_DIR 指向它"
)
VECTORS_HINT = "请先运行 bootstrap，或执行 uv run python -m etl.build_vectors"


class CLIError(RuntimeError):
    """可预期的失败：打印原因并以非零码退出，不打印堆栈。"""


# ---- 小工具 ----


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _manifest_version(bundle_dir: str | Path) -> str | None:
    """只读 manifest.json 取版本，供 ``version`` 使用（不做整包校验）。"""
    path = Path(bundle_dir) / MANIFEST_NAME
    if not path.is_file():
        return None
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get("bundle_version") or "")
    except (OSError, ValueError):
        return None


def _graph_version(settings: Settings) -> str | None:
    """读图中已导入的 bundle_version；没有 Meta 节点时返回 ``None``。"""
    driver = GraphDatabase.driver(
        settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password)
    )
    try:
        with driver.session() as session:
            record = session.run(
                "MATCH (m:TCM_Meta {key: 'bundle_version'}) "
                "RETURN m.payload AS payload LIMIT 1"
            ).single()
    finally:
        driver.close()

    if not record:
        return None
    try:
        return json.loads(record["payload"]).get("version")
    except (TypeError, ValueError):
        return None


def _load_bundle(settings: Settings) -> Bundle:
    root = Path(settings.bundle_dir)
    if not (root / MANIFEST_NAME).is_file():
        raise CLIError(f"发布包不存在或缺少 manifest: {root}。{BUNDLE_HINT}")
    try:
        return load_bundle(root)
    except ValueError as exc:
        raise CLIError(f"发布包校验失败（{root}）：{exc}") from exc


# ---- bootstrap ----


def _vectors_up_to_date(bundle: Bundle, out_dir: Path) -> bool:
    """清单版本与语料哈希都一致才算同源，此时无需重建。"""
    manifest_path = out_dir / VECTORS_MANIFEST_NAME
    vectors_path = out_dir / VECTORS_NAME
    if not manifest_path.is_file() or not vectors_path.is_file():
        return False
    try:
        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if str(meta.get("bundle_version")) != bundle.version:
        return False
    path = locate_formulas(out_dir, bundle.root)
    return path is not None and str(meta.get("corpus_sha256")) == _sha256(path)


def _publish_formulas(bundle: Bundle, out_dir: Path) -> str:
    """把语料发布到产物目录。

    语料是**向量库的元数据**（向量行序 ↔ 语料行序），不是知识；发布包只是它的
    离线来源。发到产物目录之后，在线只读产物目录，发布包可以整个删掉。
    """
    src = bundle.path("corpus/corpus.jsonl")
    dst = out_dir / FORMULAS_NAME
    if dst.is_file() and _sha256(dst) == _sha256(src):
        return "skip"
    out_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)
    return "copy"


def _build_vectors(bundle: Bundle, out_dir: Path) -> None:
    try:
        from etl.build_vectors import build as build_vectors
    except ImportError as exc:  # 打包安装后没有 etl/；bootstrap 是本仓库的运维命令
        raise CLIError("无法导入 etl.build_vectors，请在仓库根目录执行 bootstrap") from exc

    from .retrieval.onnx_embed import OnnxEmbeddings

    build_vectors(
        bundle_dir=bundle.root,
        out_dir=out_dir,
        embedder=OnnxEmbeddings(out_dir / MODEL_DIRNAME),
    )


def cmd_bootstrap(args: argparse.Namespace, settings: Settings) -> int:
    bundle = _load_bundle(settings)

    try:
        graph_version = _graph_version(settings)
    except Exception as exc:  # 连接/认证失败
        raise CLIError(f"连接 Neo4j 失败（{settings.neo4j_uri}）：{exc}") from exc

    if graph_version == bundle.version:
        graph_action = "skip"
    else:
        from etl.import_graph import import_bundle

        try:
            import_bundle(bundle, settings)
        except Exception as exc:
            raise CLIError(f"导入图谱失败：{exc}") from exc
        graph_action = "import"

    out_dir = Path(settings.artifact_dir)
    formulas_action = _publish_formulas(bundle, out_dir)
    if _vectors_up_to_date(bundle, out_dir):
        vectors_action = "skip"
    else:
        _build_vectors(bundle, out_dir)
        vectors_action = "build"

    try:
        from etl.verify import verify
    except ImportError as exc:
        raise CLIError("无法导入 etl.verify，请在仓库根目录执行 bootstrap") from exc

    result = verify(bundle, settings)
    if not result["ok"]:
        raise CLIError(f"verify 失败：{result['mismatched']}")

    print(
        f"bootstrap ok bundle={bundle.version} graph={graph_action} "
        f"formulas={formulas_action} vectors={vectors_action} verify=ok "
        f"atoms={result['actual']['atoms']} syndromes={result['actual']['syndromes']} "
        f"herbs={result['actual']['herbs']} formulas={result['actual']['formulas']}"
    )
    return 0


# ---- diagnose ----


def _require_vectors(settings: Settings) -> Path:
    out_dir = Path(settings.artifact_dir)
    missing = [
        name
        for name in (VECTORS_NAME, VECTORS_MANIFEST_NAME)
        if not (out_dir / name).is_file()
    ]
    if missing:
        raise CLIError(f"缺少向量产物 {missing}（{out_dir}）。{VECTORS_HINT}")
    return out_dir


def _evidence_names(state: InferenceState, repo: object) -> list[str]:
    names: list[str] = []
    for atom_id in state.evidence:
        try:
            names.append(repo.atom(atom_id)["name"])  # type: ignore[attr-defined]
        except KeyError:
            names.append(atom_id)
    return names


def _payload(state: InferenceState, repo: object, version: str, llm_used: bool) -> dict:
    snapshot = state.diagnosis if isinstance(state.diagnosis, DiagnosisSnapshot) else None
    top = snapshot.top if snapshot is not None else None
    result = state.formulas if isinstance(state.formulas, Result) else None
    followup = state.followup if isinstance(state.followup, FollowupRequest) else None
    ancient = state.ancient

    payload = {
        "bundle_version": version,
        "stage": str(state.stage),
        "syndrome": (
            {
                "id": top.syndrome_id,
                "name": top.name,
                "tier": top.tier,
                "score": top.score,
                "m": top.m,
                "s": top.s,
            }
            if top is not None
            else None
        ),
        "candidates": [
            {"id": c.syndrome_id, "name": c.name, "tier": c.tier, "score": c.score}
            for c in (snapshot.candidates[:3] if snapshot is not None else [])
        ],
        "primary_formula": result.primary[0].name if result and result.primary else None,
        "backup_formulas": [f.name for f in result.backup] if result else [],
        "blocked_formulas": [f.name for f in result.blocked] if result else [],
        "followup": list(followup.questions) if followup is not None else [],
        "evidence": _evidence_names(state, repo),
        "ancient": (
            {
                "status": ancient.status,
                "names": [hit.name for hit in ancient.merged],
            }
            if ancient is not None
            else None
        ),
        "warnings": list(result.warnings) if result else [],
        "llm": llm_used,
    }
    return payload


def _print_payload(payload: dict) -> None:
    syndrome = payload["syndrome"]
    if syndrome:
        print(
            f"证型: {syndrome['name']}（{syndrome['id']}） | 档位: {syndrome['tier']} "
            f"| 分数: {syndrome['score']}（主{syndrome['m']}/次{syndrome['s']}）"
        )
    else:
        print("证型: 未达到疑似档 | 档位: - | 分数: -")

    if payload["candidates"]:
        print("候选: " + "；".join(
            f"{c['name']}({c['tier']},{c['score']})" for c in payload["candidates"]
        ))
    print(f"首选方: {payload['primary_formula'] or '-'}")
    if payload["backup_formulas"]:
        print("备选方: " + "、".join(payload["backup_formulas"]))
    if payload["blocked_formulas"]:
        print("已拦截: " + "、".join(payload["blocked_formulas"]))
    print(f"追问: {'；'.join(payload['followup']) or '-'}")
    if payload["evidence"]:
        print("证据: " + "、".join(payload["evidence"]))
    ancient = payload["ancient"]
    if ancient is not None:
        names = "、".join(ancient["names"][:5]) or "-"
        print(f"古籍: {ancient['status']} | {names}")
    if payload["warnings"]:
        print("提示: " + "；".join(payload["warnings"]))
    print(f"bundle={payload['bundle_version']} stage={payload['stage']} llm={payload['llm']}")


def _read_tongue_json(value: str) -> dict:
    """读取 ``--tongue-json``：文件路径或 ``-``（stdin）。"""
    if value == "-":
        raw = sys.stdin.read()
    else:
        try:
            raw = Path(value).read_text(encoding="utf-8")
        except OSError as exc:
            raise CLIError(f"无法读取舌象 payload（{value}）：{exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise CLIError(f"舌象 payload 不是合法 JSON（{value}）：{exc}") from exc
    if not isinstance(data, dict):
        raise CLIError("舌象 payload 顶层必须是对象")
    return data


def cmd_diagnose(args: argparse.Namespace, settings: Settings) -> int:
    text = (args.text or "").strip()
    if not text and not args.tongue_json:
        raise CLIError("--text 与 --tongue-json 至少提供一个")

    bundle = _load_bundle(settings)
    out_dir = _require_vectors(settings)

    from .graph.neo4j_repo import Neo4jRepository
    from .retrieval.ancient import AncientRetriever
    from .retrieval.onnx_embed import OnnxEmbeddings

    try:
        repo = Neo4jRepository(settings)
    except Exception as exc:  # 连接失败、Meta 缺失
        raise CLIError(f"无法加载图谱知识（{settings.neo4j_uri}）：{exc}；请先运行 bootstrap") from exc

    try:
        try:
            embedder = OnnxEmbeddings(out_dir / MODEL_DIRNAME)
        except FileNotFoundError as exc:
            raise CLIError(f"嵌入模型不可用：{exc}") from exc

        llm = None
        if args.llm:
            from .llm.chat import LLMUnavailable, build_chat

            try:
                llm = build_chat(settings)
            except LLMUnavailable as exc:
                print(f"警告：LLM 不可用，降级为规则路径（{exc}）", file=sys.stderr)

        service = InferenceService(
            repo,
            embedder=embedder,
            llm=llm,
            ancient=AncientRetriever(bundle, out_dir, embedder),
        )
        state = service.new_session("cli")
        if text:
            state = service.submit_text(state, text)

        if args.tongue_json:
            from .contracts import ContractError, load_tongue_payload

            try:
                evidences = load_tongue_payload(_read_tongue_json(args.tongue_json))
            except ContractError as exc:
                raise CLIError(f"舌象 payload 不符合契约：{exc}") from exc
            for evidence in evidences:
                state = service.submit_evidence(state, evidence)

        if state.evidence:
            state = service.run_diagnose(state)
            state = service.run_followup(state)
            try:
                state = service.run_formulas(state)
            except StepNotReady:
                pass  # top 为空：只出追问，不出方
            if isinstance(state.formulas, Result) and state.formulas.has_formula:
                state = service.run_ancient(state)

        payload = _payload(state, repo, repo.bundle_version(), llm is not None)
        if not state.evidence:
            payload["warnings"].append("no_atoms: 未识别到任何症状原子，请补充描述")
    finally:
        repo.close()

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=1))
    else:
        _print_payload(payload)
    return 0


# ---- version ----


def cmd_version(args: argparse.Namespace, settings: Settings) -> int:
    version = _manifest_version(settings.bundle_dir)
    print(f"state_schema={STATE_SCHEMA}")
    print(f"bundle_version={version or '<unknown>'}")
    print(f"embed_model={settings.embed_model}")
    print(f"llm_model={settings.llm_model}")
    return 0


# ---- 入口 ----


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tcm-inference", description="中医辨证推理服务的运维与调试命令"
    )
    sub = parser.add_subparsers(dest="command", required=True)

    boot = sub.add_parser(
        "bootstrap",
        help="导入发布包、构建向量并校验（幂等）",
        description="导入发布包、构建向量、跑 verify 对账；重复执行时全部跳过。",
    )
    boot.set_defaults(handler=cmd_bootstrap)

    diag = sub.add_parser(
        "diagnose",
        help="对一句自由文本跑完整推理链路",
        description="Neo4j + ONNX 嵌入 + 可选 LLM；文本与舌象契约 payload 可单用或并用。",
    )
    diag.add_argument(
        "--text", help="患者自述，如「胃脘隐痛，喜温喜按」；与 --tongue-json 至少给一个"
    )
    diag.add_argument(
        "--tongue-json",
        metavar="FILE|-",
        help="舌象契约 payload（tongue_atoms.v1）文件，- 表示从 stdin 读取",
    )
    diag.add_argument("--json", action="store_true", help="输出 JSON")
    diag.add_argument("--llm", action="store_true", help="启用 LLM（默认不用）")
    diag.set_defaults(handler=cmd_diagnose)

    ver = sub.add_parser(
        "version",
        help="打印 state schema、发布包版本与模型名",
        description="打印 state schema、发布包版本（若可读）与模型名。",
    )
    ver.set_defaults(handler=cmd_version)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return args.handler(args, Settings())
    except CLIError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
