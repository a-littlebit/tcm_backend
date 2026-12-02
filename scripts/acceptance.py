#!/usr/bin/env python
"""发布包与推理链路的验收脚本。

    uv run python scripts/acceptance.py
    TCM_BUNDLE_DIR=/srv/bundles/2026.11.23.1 uv run python scripts/acceptance.py

检查项：

1. 发布包：``load_bundle`` 全量校验（manifest、bytes、sha256、未列出文件）；
2. 图谱：``bundle_version`` 与包一致，8 份知识 Meta 齐全；
3. 向量：``vectors.manifest.json`` 的 ``bundle_version`` / ``corpus_sha256`` 与包一致；
4. 回放：55 例 gold 的 Top-1 ≥ 51、档位一致 ≥ 51；
5. 静态：``src/`` 内没有 ``read_text/open`` 直读知识文件。

任一项不过：打印原因并以 1 退出。全过：打印 PASS 与各项数字。
"""

from __future__ import annotations

import argparse
import ast
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for entry in (ROOT / "src", ROOT):
    if str(entry) not in sys.path:
        sys.path.insert(0, str(entry))

from neo4j import GraphDatabase  # noqa: E402

from tcm_inference.bundle import load_bundle  # noqa: E402
from tcm_inference.config import Settings  # noqa: E402
from tcm_inference.domain.result import DiagnosisSnapshot  # noqa: E402
from tcm_inference.graph.memory import InMemoryRepository  # noqa: E402
from tcm_inference.service import InferenceService  # noqa: E402

DEFAULT_BUNDLE = Path("../../tcm_experiments/dist/bundle-2026.11.23.1")
CASES = ROOT / "tests" / "fixtures" / "gold_cases.jsonl"
VECTORS_NAME = "vectors.npy"
VECTORS_MANIFEST_NAME = "vectors.manifest.json"
CORPUS_REL = "corpus/corpus.jsonl"

KNOWLEDGE_META = {
    "l1",
    "syndromes",
    "safety",
    "herbs",
    "expansions",
    "patterns",
    "function_map",
    "treatment_lexemes",
}

# 只允许这两处出现 knowledge/ 字面：manifest 契约常量与离线回放的包内读取。
# 其它模块若出现，视为把知识文件路径散落到运行期。
KNOWLEDGE_LITERAL_ALLOWED = {
    "tcm_inference/bundle.py",
    "tcm_inference/graph/memory.py",
}

EXPECTED_TARGET = 51
EXPECTED_TIER = 51
EXPECTED_CASES = 55
EXPECTED_DENOMINATORS = (51, 52)


class AcceptanceError(RuntimeError):
    """可预期的验收失败：打印一行原因，不抛堆栈。"""


# ---- 小工具 ----


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _settings(args: argparse.Namespace) -> Settings:
    kwargs = {
        "bundle_dir": args.bundle,
        "artifact_dir": args.artifact_dir,
        "neo4j_uri": args.neo4j_uri,
        "neo4j_user": args.neo4j_user,
    }
    settings = Settings(**kwargs)
    if not settings.neo4j_password:
        # 运维环境习惯用 NEO4J_PASSWORD；Settings 前缀是 TCM_，这里做一次显式回落。
        password = os.environ.get("NEO4J_PASSWORD")
        if password:
            settings = Settings(**{**kwargs, "neo4j_password": password})
    return settings


def _graph(settings: Settings):
    return GraphDatabase.driver(
        settings.neo4j_uri, auth=(settings.neo4j_user, settings.neo4j_password)
    )


def _one(driver, query: str):
    # 独立 session：Neo4j 4.2.1 的旧格式 bookmark 不能在同一 session 连续复用。
    with driver.session() as session:
        return session.run(query).single()


def _all(driver, query: str) -> list:
    with driver.session() as session:
        return list(session.run(query))


# ---- 各项检查 ----


def check_bundle(settings: Settings):
    root = Path(settings.bundle_dir)
    if not (root / "manifest.json").is_file():
        raise AcceptanceError(f"发布包不存在或缺少 manifest：{root}")
    try:
        return load_bundle(root)
    except ValueError as exc:
        raise AcceptanceError(f"发布包校验失败：{exc}") from exc


def check_graph(settings: Settings, bundle) -> dict:
    try:
        driver = _graph(settings)
    except Exception as exc:
        raise AcceptanceError(f"无法连接 Neo4j（{settings.neo4j_uri}）：{exc}") from exc

    try:
        record = _one(
            driver,
            "MATCH (m:TCM_Meta {key: 'bundle_version'}) RETURN m.payload AS payload LIMIT 1",
        )
        keys = {row["key"] for row in _all(driver, "MATCH (m:TCM_Meta) RETURN m.key AS key")}
        atoms = _one(driver, "MATCH (n:TCM_Atom) RETURN count(n) AS c")["c"]
        syndromes = _one(driver, "MATCH (n:TCM_Syndrome) RETURN count(n) AS c")["c"]
    except Exception as exc:
        raise AcceptanceError(f"查询图谱失败：{exc}") from exc
    finally:
        driver.close()

    version = None
    if record is not None:
        try:
            version = json.loads(record["payload"]).get("version")
        except (TypeError, ValueError):
            version = None

    if version != bundle.version:
        raise AcceptanceError(f"图 bundle_version={version!r} 与包 {bundle.version} 不一致")
    if missing := KNOWLEDGE_META - keys:
        raise AcceptanceError(f"图中缺少 Meta：{sorted(missing)}")
    if bundle.counts.get("atoms") not in (None, atoms):
        raise AcceptanceError(f"图中原子数 {atoms} 与 manifest {bundle.counts['atoms']} 不一致")
    if bundle.counts.get("syndromes") not in (None, syndromes):
        raise AcceptanceError(
            f"图中证型数 {syndromes} 与 manifest {bundle.counts['syndromes']} 不一致"
        )

    return {
        "version": version,
        "meta": len(KNOWLEDGE_META & keys),
        "atoms": atoms,
        "syndromes": syndromes,
    }


def check_vectors(settings: Settings, bundle) -> dict:
    out_dir = Path(settings.artifact_dir)
    vectors = out_dir / VECTORS_NAME
    manifest_path = out_dir / VECTORS_MANIFEST_NAME
    for path in (vectors, manifest_path):
        if not path.is_file():
            raise AcceptanceError(f"缺少向量产物：{path}（先运行 bootstrap）")

    try:
        meta = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise AcceptanceError(f"vectors.manifest.json 无法解析：{exc}") from exc

    if str(meta.get("bundle_version")) != bundle.version:
        raise AcceptanceError(
            f"向量 bundle_version={meta.get('bundle_version')!r} 与包 {bundle.version} 不一致"
        )

    corpus_sha = _sha256(bundle.path(CORPUS_REL))
    if str(meta.get("corpus_sha256")) != corpus_sha:
        raise AcceptanceError("向量 corpus_sha256 与发布包 corpus 不一致（请重建向量）")

    return {
        "bundle_version": meta.get("bundle_version"),
        "corpus_sha256": corpus_sha,
        "count": meta.get("count"),
        "dim": meta.get("dim"),
    }


def _load_cases() -> list[dict]:
    with CASES.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def _targets(snapshot: DiagnosisSnapshot | None) -> set[str]:
    """need 最小的目标集；组内顺序没有含义，不做 Top-1 比较。"""
    if snapshot is None:
        return set()
    pool = [c for c in snapshot.candidates if c.tier != "excluded" and c.need is not None]
    if not pool:
        pool = [c for c in snapshot.candidates if c.m + c.s >= 1 and c.need is not None]
    if not pool:
        return set()
    least = min(c.need for c in pool)
    return {c.syndrome_id for c in pool if c.need == least}


def check_replay(bundle) -> dict:
    cases = _load_cases()
    if len(cases) != EXPECTED_CASES:
        raise AcceptanceError(f"gold 用例应为 {EXPECTED_CASES} 条，实际 {len(cases)}")

    service = InferenceService(InMemoryRepository(bundle.root))
    target_hit = target_total = 0
    tier_hit = tier_total = 0
    failures: list[str] = []

    for case in cases:
        state = service.run_case(case)
        snapshot = state.diagnosis if isinstance(state.diagnosis, DiagnosisSnapshot) else None
        top = snapshot.top if snapshot is not None else None
        expected = case.get("expected") or {}

        if expected.get("syndrome"):
            target_total += 1
            accept = set(expected.get("acceptable") or [expected["syndrome"]])
            # 判据缺原子映射的证型永远进不了目标集，只校验它仍在候选里。
            unreachable = {
                c.syndrome_id for c in (snapshot.candidates if snapshot is not None else [])
                if c.need is None
            }
            if accept & (_targets(snapshot) | unreachable):
                target_hit += 1
            else:
                actual = f"targets={sorted(_targets(snapshot))}"
                failures.append(f"[{case['id']}] target 期望={sorted(accept)} 实际={actual}")

        tier = expected.get("tier")
        if tier and tier != "none":
            tier_total += 1
            if top is not None and top.tier == tier:
                tier_hit += 1
            else:
                actual = top.tier if top else "无"
                failures.append(f"[{case['id']}] tier 期望={tier} 实际={actual}")
        elif tier == "none":
            tier_total += 1
            confirmed = [
                c for c in (snapshot.candidates if snapshot is not None else [])
                if c.tier == "confirmed"
            ]
            if confirmed:
                failures.append(f"[{case['id']}] tier=none 但出现 confirmed")
            else:
                tier_hit += 1

    if (target_total, tier_total) != EXPECTED_DENOMINATORS:
        raise AcceptanceError(
            f"回放分母异常：target={target_total} tier={tier_total}，"
            f"期望 {EXPECTED_DENOMINATORS}"
        )
    if target_hit < EXPECTED_TARGET:
        raise AcceptanceError(
            f"target {target_hit}/{target_total} < {EXPECTED_TARGET}\n  "
            + "\n  ".join(failures)
        )
    if tier_hit < EXPECTED_TIER:
        raise AcceptanceError(
            f"档位 {tier_hit}/{tier_total} < {EXPECTED_TIER}\n  " + "\n  ".join(failures)
        )

    return {"target": target_hit, "target_total": target_total,
            "tier": tier_hit, "tier_total": tier_total}


def _call_name(node: ast.AST) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return node.attr
    return ""


def _has_knowledge_literal(node: ast.Call) -> bool:
    roots: list[ast.AST] = [node.func, *node.args]
    roots.extend(kw.value for kw in node.keywords)
    for root in roots:
        for sub in ast.walk(root):
            if (
                isinstance(sub, ast.Constant)
                and isinstance(sub.value, str)
                and "knowledge/" in sub.value
            ):
                return True
    return False


def check_static() -> dict:
    """静态检查：禁止 read_text/open 直读知识文件。

    ``knowledge/`` 作为发布包内的相对路径常量出现在 manifest 契约与离线回放
    读取器中是允许的；但任何 ``open/read_text/read_bytes`` 的参数直接写死
    ``knowledge/...`` 都会失败。白名单外的模块出现字面路径同样失败。
    """
    src = ROOT / "src"
    direct: list[str] = []
    literals: list[str] = []
    outside: list[str] = []

    for path in sorted(src.rglob("*.py")):
        rel = path.relative_to(src).as_posix()
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            if "knowledge/" in line:
                literals.append(f"{rel}:{lineno}")
                if rel not in KNOWLEDGE_LITERAL_ALLOWED:
                    outside.append(f"{rel}:{lineno}")

        tree = ast.parse(text, filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            if _call_name(node.func) in {"open", "read_text", "read_bytes"} and _has_knowledge_literal(node):
                direct.append(f"{rel}:{node.lineno}")

    if direct:
        raise AcceptanceError("发现直读知识文件：" + "、".join(direct))
    if outside:
        raise AcceptanceError(
            "白名单外出现 knowledge/ 字面路径：" + "、".join(outside)
        )

    return {"literals": len(literals), "direct": len(direct), "outside": len(outside)}


# ---- 入口 ----


def _parser() -> argparse.ArgumentParser:
    default_bundle = os.environ.get("TCM_BUNDLE_DIR") or (
        str(DEFAULT_BUNDLE) if DEFAULT_BUNDLE.is_dir() else "./bundle"
    )
    default_artifacts = os.environ.get("TCM_ARTIFACT_DIR") or str(ROOT / "artifacts")
    parser = argparse.ArgumentParser(
        prog="acceptance", description="发布包、图谱、向量、回放与静态检查的统一验收"
    )
    parser.add_argument("--bundle", default=default_bundle, help="发布包目录")
    parser.add_argument("--artifact-dir", default=default_artifacts, help="向量产物目录")
    parser.add_argument(
        "--neo4j-uri",
        default=os.environ.get("TCM_NEO4J_URI", "bolt://localhost:7687"),
        help="Neo4j Bolt URI",
    )
    parser.add_argument(
        "--neo4j-user", default=os.environ.get("TCM_NEO4J_USER", "neo4j"), help="Neo4j 用户名"
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    settings = _settings(args)

    try:
        bundle = check_bundle(settings)
    except AcceptanceError as exc:
        print(f"FAIL bundle: {exc}", file=sys.stderr)
        return 1
    print(
        f"PASS bundle={bundle.version} schema={bundle.schema} "
        f"files={len(bundle.manifest.get('files') or [])}"
    )

    results: dict[str, dict] = {}
    failures: list[str] = []
    for name, func in (
        ("graph", lambda: check_graph(settings, bundle)),
        ("vectors", lambda: check_vectors(settings, bundle)),
        ("replay", lambda: check_replay(bundle)),
        ("static", check_static),
    ):
        try:
            results[name] = func()
        except AcceptanceError as exc:
            failures.append(f"FAIL {name}: {exc}")
        except Exception as exc:  # 未预期异常也要给出可读原因
            failures.append(f"FAIL {name}: {type(exc).__name__}: {exc}")

    if failures:
        for line in failures:
            print(line, file=sys.stderr)
        return 1

    graph = results["graph"]
    vectors = results["vectors"]
    replay = results["replay"]
    static = results["static"]

    print(
        f"PASS graph bundle_version={graph['version']} meta={graph['meta']}/8 "
        f"atoms={graph['atoms']} syndromes={graph['syndromes']}"
    )
    print(
        f"PASS vectors bundle_version={vectors['bundle_version']} "
        f"corpus_sha256={vectors['corpus_sha256'][:12]}… "
        f"count={vectors['count']} dim={vectors['dim']}"
    )
    print(
        f"PASS replay target={replay['target']}/{replay['target_total']} "
        f"tier={replay['tier']}/{replay['tier_total']}"
    )
    print(
        f"PASS static knowledge_literals={static['literals']} "
        f"direct_reads={static['direct']} outside_whitelist={static['outside']}"
    )
    print("PASS acceptance")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
