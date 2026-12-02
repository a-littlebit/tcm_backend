"""55 例回放：Agent 的「最少工具序列」不得改变辨证与出方结论。

后端直调（``service.run_case``）是基准。这里用脚本化的 Oracle 模型模拟
**最省事的 Agent 行为**——把规则归一的原子原样录入、然后辨证、然后出方——
再比对 top1 与首选方。任何工具实现上的偏差（丢原子、清空下游过头、闸门口径
不一致）都会在这里变成不一致。

舌脉不走 Agent 工具（面板上传），所以在跑回合之前用 ``update_state`` 预置，
与真实链路一致。
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path

import pytest
from langchain_core.messages import AIMessage

from tcm_agent.session import SessionStore
from tcm_inference.domain.evidence import Evidence
from tcm_inference.graph.memory import InMemoryRepository
from tcm_inference.service import InferenceService
from tcm_inference.steps.base import Deps

CASES = Path(__file__).parent / "fixtures" / "gold_cases.jsonl"
DEFAULT_BUNDLE = Path("../../tcm_experiments/dist/bundle-2026.11.23.1")

_MODALITY = {"tongue": "tongue_model", "pulse": "pulse_device"}


def _bundle_dir() -> Path:
    raw = os.environ.get("TCM_BUNDLE_DIR")
    return Path(raw) if raw else DEFAULT_BUNDLE


@pytest.fixture(scope="module")
def repo():
    root = _bundle_dir()
    if not root.is_dir():
        pytest.skip(f"发布包不存在：{root}（可用 TCM_BUNDLE_DIR 指定）")
    return InMemoryRepository(root)


def _cases() -> list[dict]:
    with CASES.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class OracleLLM:
    """按「原子 → 辨证 → 出方 → 收尾」的最短路径回话，不看模型输出。"""

    def __init__(self, atom_ids: list[str], atoms: dict | None = None) -> None:
        self.atom_ids = atom_ids
        self.names = {aid: rec["name"] for aid, rec in (atoms or {}).items()}
        self.step = 0

    def bind_tools(self, specs: list[dict]):
        self.bound = [spec["function"]["name"] for spec in specs]
        return self

    def invoke(self, messages: list) -> AIMessage:
        self.step += 1
        if self.step == 1:
            return AIMessage(content="", tool_calls=[{
                "name": "add_symptoms",
                "args": {"items": [{"name": self.names.get(aid, aid)} for aid in self.atom_ids]},
                "id": "c1",
            }])
        if self.step == 2:
            return AIMessage(content="", tool_calls=[{"name": "diagnose", "args": {}, "id": "c2"}])
        if "recommend_formulas" in getattr(self, "bound", []):
            return AIMessage(content="", tool_calls=[{
                "name": "recommend_formulas", "args": {}, "id": "c3",
            }])
        return AIMessage(content="（完成）")


def _run_case(case: dict, repo) -> tuple[dict, dict]:
    deps = Deps(repo=repo)
    direct = InferenceService(repo).run_case(case)

    # 文本→原子的结果已离线冻结在 case 里（运行期不再做词法解析）
    atom_ids = [a["id"] for a in case.get("atoms") or []]
    llm = OracleLLM(atom_ids, repo.atoms())
    store = SessionStore(deps, llm)
    session = store.create(str(case["id"]))

    modality = [
        Evidence(
            atom_id=item["atom_id"],
            source=_MODALITY[str(item.get("source"))],
            confidence=1.0,
        )
        for item in case.get("modality") or []
    ]
    if modality:
        state = session.values()["inference"]
        for ev in modality:
            state = state.with_evidence(ev)
        store.graph.update_state(session.config, {"inference": state})

    async def turn() -> None:
        async for _event in session.respond(case.get("text") or ""):
            pass

    asyncio.run(turn())
    view = session.snapshot()
    store.close()

    return (
        {
            "syndrome": direct.diagnosis.top.syndrome_id if direct.diagnosis and direct.diagnosis.top else None,
            "tier": direct.diagnosis.top.tier if direct.diagnosis and direct.diagnosis.top else None,
            "formula": direct.formulas.primary[0].name if direct.formulas and direct.formulas.primary else None,
            "stage": str(direct.stage),
        },
        {
            "syndrome": (view.diagnosis.top or {}).get("syndrome_id"),
            "tier": (view.diagnosis.top or {}).get("tier"),
            "formula": view.formulas.primary,
            "stage": view.stage,
        },
    )


def test_agent_sequence_matches_direct_call(repo) -> None:
    mismatched: list[str] = []
    checked_formula = 0

    for case in _cases():
        direct, via_agent = _run_case(case, repo)
        if direct["syndrome"] != via_agent["syndrome"] or direct["tier"] != via_agent["tier"]:
            mismatched.append(
                f"[{case['id']}] 直调 {direct['syndrome']}/{direct['tier']} "
                f"vs Agent {via_agent['syndrome']}/{via_agent['tier']}"
            )
            continue
        if direct["formula"]:
            checked_formula += 1
            if direct["formula"] != via_agent["formula"]:
                mismatched.append(
                    f"[{case['id']}] 首选方 直调 {direct['formula']} "
                    f"vs Agent {via_agent['formula']}"
                )

    if mismatched:
        print("\n不一致用例：")
        for line in mismatched:
            print("  " + line)

    assert not mismatched, f"{len(mismatched)} 例不一致"
    # 出方条件收紧为「唯一 confirmed」后，55 例里约 23 例会真正出方；
    # 多证成立与证据不足的用例只对照辨证结论。
    assert checked_formula >= 20, f"出方对照样本太少（{checked_formula}），回归失去意义"
