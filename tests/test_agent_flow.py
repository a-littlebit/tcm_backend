"""Agent 层图与工具：阶段迁移、权限、冻结、红旗、动态绑定。

全部用 FakeLLM 脚本化，不联网、不读发布包：这里锁的是**编排语义**，不是模型
能力。真实模型的输出可以在实验里跑，不能进 CI。
"""

from __future__ import annotations

import asyncio
import itertools
import json
import threading

from langchain_core.messages import AIMessage, SystemMessage, ToolMessage

from tcm_agent.session import SessionStore
from tcm_agent.state import STAGE_TOOLS
from tcm_agent.tools import build_registry
from tcm_inference.domain.evidence import Evidence
from tcm_inference.domain.state import Stage

_ids = itertools.count(1)


class FakeLLM:
    """按脚本依次返回消息；脚本用完就只说话，保证循环一定收敛。"""

    def __init__(self, script: list[tuple]) -> None:
        self.script = list(script)
        self.bound: list[list[str]] = []
        self.messages_seen: list[list] = []

    def bind_tools(self, specs: list[dict]) -> "FakeLLM":
        self.bound.append([spec["function"]["name"] for spec in specs])
        return self

    def invoke(self, messages: list):
        self.messages_seen.append(messages)
        if not self.script:
            return AIMessage(content="（脚本结束）")
        step = self.script.pop(0)
        if step[0] == "say":
            return AIMessage(content=step[1])
        _, name, args = step
        return AIMessage(
            content="",
            tool_calls=[{"name": name, "args": args, "id": f"call_{next(_ids)}"}],
        )


def _context(llm: "FakeLLM", turn: int = -1) -> str:
    """某次调用的上下文快照。按类型取，不按位置取——它排在消息列表末尾。"""
    systems = [m for m in llm.messages_seen[turn] if isinstance(m, SystemMessage)]
    assert len(systems) == 2, "应有一条角色提示 + 一条上下文快照"
    return systems[-1].content


def _last_tool_payload(llm: "FakeLLM", turn: int = -1) -> dict:
    """某次调用里最后一条工具结果的 JSON 信封。"""
    tool_msgs = [m for m in llm.messages_seen[turn] if isinstance(m, ToolMessage)]
    assert tool_msgs, "该次调用应带工具结果"
    return json.loads(tool_msgs[-1].content)


def tool(name: str, **args) -> tuple:
    return ("tool", name, args)


def say(text: str) -> tuple:
    return ("say", text)


def _store(deps, llm) -> SessionStore:
    return SessionStore(deps, llm)


async def run_turn(session, text: str) -> list[dict]:
    return [event.data | {"type": event.type} async for event in session.respond(text)]


def _tool_results(events: list[dict]) -> list[dict]:
    return [e for e in events if e["type"] == "tool_result"]


# ---- 主流程 ----


def test_followup_then_formulate_then_finish(fake_deps) -> None:
    llm = FakeLLM([
        # 第 1 轮：只录两个症状，证据不足
        tool("add_symptoms", items=[
            {"name": "胃脘隐痛", "raw": "胃隐隐作痛"},
            {"name": "喜温喜按", "raw": "按着舒服"},
        ]),
        tool("diagnose"),
        say("还需要问几个问题"),
        # 第 2 轮：补齐其余症状后出方
        tool("add_symptoms", items=[
            {"name": "口苦"}, {"name": "食欲不振"}, {"name": "大便溏薄"},
            {"name": "舌淡"}, {"name": "苔白"}, {"name": "脉沉弱"},
        ]),
        tool("diagnose"),
        tool("recommend_formulas"),
        tool("finish", summary="寒热错杂，半夏泻心汤"),
        say("已出方"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    first = asyncio.run(run_turn(session, "胃隐隐作痛，按着舒服"))
    view = session.snapshot()
    assert view.stage == Stage.AWAITING_FOLLOWUP.value
    assert view.diagnosis.sufficiency == "insufficient"
    assert view.followup.questions, "证据不足时必须给出追问"
    assert _tool_results(first)[-1]["ok"] is True

    asyncio.run(run_turn(session, "还口苦，吃不下，大便稀，舌淡苔白"))
    view = session.snapshot()
    assert view.stage == Stage.COMPLETED.value
    assert view.diagnosis.top is not None
    assert view.formulas.primary == "半夏泻心汤"
    assert view.frozen is True
    store.close()


def test_tools_are_bound_by_stage(fake_deps) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}, {"name": "喜温喜按"}]),
        tool("diagnose"),
        say("好"),
        say("好"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    asyncio.run(run_turn(session, "胃隐隐作痛，喜温喜按"))

    assert llm.bound[0] == [
        name for name in STAGE_TOOLS[Stage.CREATED]
        if name in build_registry(fake_deps)
    ]
    assert set(llm.bound[-1]) <= set(STAGE_TOOLS[Stage.AWAITING_FOLLOWUP])
    store.close()


def test_prompt_injects_data_not_permissions(fake_deps) -> None:
    llm = FakeLLM([say("好")])
    store = _store(fake_deps, llm)
    asyncio.run(run_turn(store.create("s1"), "胃隐隐作痛"))

    system = _context(llm, 0)
    assert "【当前状态】created" in system
    assert "本阶段" not in system and "可做" not in system
    store.close()


def test_context_sits_at_tail_for_prefix_cache(fake_deps) -> None:
    """上下文快照必须排在消息列表末尾。

    角色提示与历史消息构成稳定前缀，provider 的 prefix cache 才能命中；
    放在第 2 位时快照每次调用都变，从第 2 个 token 起前缀就分叉。
    """
    llm = FakeLLM([say("好")])
    store = _store(fake_deps, llm)
    asyncio.run(run_turn(store.create("s1"), "胃隐隐作痛"))

    messages = llm.messages_seen[0]
    assert isinstance(messages[0], SystemMessage)
    assert "医生助理" in messages[0].content          # 角色提示在最前，稳定
    assert isinstance(messages[-1], SystemMessage)
    assert "【当前状态】created" in messages[-1].content  # 快照在最后，每次重算
    assert sum(1 for m in messages if isinstance(m, SystemMessage)) == 2
    store.close()


def test_context_reports_evidence_and_sufficiency(fake_deps) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[
            {"name": "胃脘隐痛", "raw": "胃隐隐作痛"}, {"name": "喜温喜按"}, {"name": "口苦"},
            {"name": "食欲不振"}, {"name": "大便溏薄"},
        ]),
        tool("diagnose"),
        say("第一轮结束"),
        say("第二轮"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")
    asyncio.run(run_turn(session, "完整描述"))
    asyncio.run(run_turn(session, "医生又问了一句"))

    system = _context(llm)
    assert "【已选症状】胃脘隐痛（原文：胃隐隐作痛｜Agent提取）" in system
    assert "候选证型：" in system and "寒热错杂" in system
    assert "出方充分性：充分" in system
    store.close()


# ---- 权限与阶段 ----


def test_unbound_tool_is_rejected_with_allowed_next(fake_deps) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}]),
        tool("recommend_formulas"),  # normalized 阶段不该有它
        say("好"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    events = asyncio.run(run_turn(session, "胃隐隐作痛"))
    rejected = [e for e in _tool_results(events) if not e["ok"]]

    assert rejected and rejected[0]["summary"].startswith("recommend_formulas")
    payload = _last_tool_payload(llm)
    assert payload["error"] == "step_not_ready"
    assert "add_symptoms" in payload["allowed_next"]
    assert session.snapshot().stage == Stage.NORMALIZED.value
    store.close()


def test_agent_cannot_remove_doctor_evidence(fake_deps) -> None:
    llm = FakeLLM([
        tool("remove_symptom", atom_id="L1-S001", reason="误录"),  # 医生点选的
        say("需要医生确认"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")
    # 医生先在面板上点选了「胃脘隐痛」
    store.graph.update_state(session.config, {
        "inference": session.values()["inference"].with_evidence(
            Evidence(atom_id="L1-S001", source="doctor", confidence=1.0)
        )
    })

    events = asyncio.run(run_turn(session, "把胃痛去掉"))
    payload = _last_tool_payload(llm)

    assert payload["error"] == "forbidden_doctor_evidence"
    assert payload["requires_confirmation"] is True
    assert session.snapshot().evidence[0].status == "active"
    assert _tool_results(events)[0]["ok"] is False
    store.close()


def test_agent_removes_its_own_evidence(fake_deps) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}, {"name": "喜温喜按"}]),
        tool("remove_symptom", atom_id="L1-S002", reason="患者否认"),
        say("已撤回"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    asyncio.run(run_turn(session, "胃隐隐作痛，喜温喜按"))
    view = session.snapshot()

    removed = [e for e in view.evidence if e.status == "removed_by_agent"]
    assert [e.atom_id for e in removed] == ["L1-S002"]
    assert removed[0].confidence == 1.0  # 原值留痕
    assert session.values()["inference"].active_ids() == {"L1-S001"}
    store.close()


def test_other_mention_flow(fake_deps) -> None:
    llm = FakeLLM([
        tool("record_other_mention", text="心里发慌"),
        tool("add_symptoms", items=[{"name": "胃脘隐痛"}]),
        say("记下了"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    asyncio.run(run_turn(session, "心里发慌，胃隐隐作痛"))
    view = session.snapshot()

    assert [m.text for m in view.other_mentions] == ["心里发慌"]
    assert "L1-X-OTHER" not in {e.atom_id for e in view.evidence}
    # 库外表述不参与辨证：证据里只剩 L1-S001
    assert session.values()["inference"].active_ids() == {"L1-S001"}
    store.close()


def test_reopen_unlocks_evidence_and_clears_diagnosis(fake_deps) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[
            {"name": "胃脘隐痛"}, {"name": "喜温喜按"}, {"name": "口苦"},
            {"name": "食欲不振"}, {"name": "大便溏薄"},
            {"name": "舌淡"}, {"name": "苔白"}, {"name": "脉沉弱"},
        ]),
        tool("diagnose"),
        tool("reopen_diagnosis", reason="患者补充了关键症状"),
        tool("add_symptoms", items=[{"name": "恶心呕吐"}]),
        say("补充完成"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    events = asyncio.run(run_turn(session, "完整的症状描述"))
    view = session.snapshot()
    inference = session.values()["inference"]

    # 补证据后回 normalized，并清空下游结论（不能拿旧辨证继续出方）
    assert view.stage == Stage.NORMALIZED.value
    assert inference.diagnosis is None and inference.formulas is None
    assert "L1-S006" in inference.active_ids()

    reopen = [e for e in _tool_results(events) if e["name"] == "reopen_diagnosis"]
    assert reopen and reopen[0]["ok"] is True
    store.close()


def test_reopen_rejected_once_formulated(fake_deps) -> None:
    llm = FakeLLM([
        tool("add_symptoms", items=[
            {"name": "胃脘隐痛"}, {"name": "喜温喜按"}, {"name": "口苦"},
            {"name": "食欲不振"}, {"name": "大便溏薄"},
        ]),
        tool("diagnose"),
        tool("recommend_formulas"),
        tool("reopen_diagnosis", reason="想改结论"),  # formulated 阶段没有这个工具
        say("好"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    asyncio.run(run_turn(session, "完整描述"))

    payload = _last_tool_payload(llm)
    assert payload["error"] == "step_not_ready"
    assert "finish" in payload["allowed_next"]
    assert session.snapshot().stage == Stage.FORMULATED.value
    store.close()


# ---- 红旗与冻结 ----


def test_red_flag_halts_and_freezes(fake_deps, monkeypatch) -> None:
    from tcm_inference import safety
    from tcm_inference.steps import redflag

    monkeypatch.setattr(
        redflag,
        "check_red_flags",
        lambda text, repo, profile=None: [
            safety.RedFlag(rule_id="RF-01", text="消化道出血征象", action="急诊", hits=("发黑",))
        ] if "发黑" in text else [],
    )

    llm = FakeLLM([
        tool("add_symptoms", items=[{"name": "胃脘隐痛", "raw": "大便发黑"}]),
        tool("add_symptoms", items=[{"name": "喜温喜按"}]),  # 应被拒绝
        say("请尽快就医"),
    ])
    store = _store(fake_deps, llm)
    session = store.create("s1")

    asyncio.run(run_turn(session, "大便发黑"))
    view = session.snapshot()

    assert view.stage == Stage.HALTED.value
    assert view.frozen is True
    assert view.diagnosis.red_flags and "消化道出血" in view.diagnosis.red_flags[0]
    payload = _last_tool_payload(llm)
    assert payload["error"] == "session_frozen"
    assert payload["allowed_next"] == []
    store.close()


def test_finished_session_rejects_further_writes(fake_deps, tmp_path) -> None:
    """冻结要跨进程成立：换一个 store、同一个 SQLite 文件，状态与阶段都在。"""
    db = tmp_path / "agent.db"
    llm = FakeLLM([
        tool("add_symptoms", items=[
            {"name": "胃脘隐痛"}, {"name": "喜温喜按"}, {"name": "口苦"},
            {"name": "食欲不振"}, {"name": "大便溏薄"},
        ]),
        tool("diagnose"),
        tool("recommend_formulas"),
        tool("finish"),
        say("结束"),
    ])
    store = SessionStore(fake_deps, llm, db_path=db)
    asyncio.run(run_turn(store.create("s1"), "完整描述"))
    assert store.snapshot_of("s1").stage == Stage.COMPLETED.value
    store.close()

    frozen_llm = FakeLLM([say("会话已结束")])
    store2 = SessionStore(fake_deps, frozen_llm, db_path=db)
    events = asyncio.run(run_turn(store2.get("s1"), "再加一个症状"))

    assert frozen_llm.bound == [], "冻结后不应进入图，也不应绑定任何工具"
    assert frozen_llm.messages_seen == [], "冻结后不应调用模型"
    assert events[-1]["type"] == "error"
    assert events[-1]["code"] == "session_frozen"
    assert store2.get("s1").snapshot().stage == Stage.COMPLETED.value
    store2.close()


# ---- 并发 ----


class GatedLLM(FakeLLM):
    """卡在模型调用里的假模型，用来制造「一轮还没结束」的窗口。"""

    def __init__(self, gate: threading.Event) -> None:
        super().__init__([])
        self.gate = gate

    def invoke(self, messages: list) -> AIMessage:
        self.messages_seen.append(messages)
        self.gate.wait(timeout=10)
        return AIMessage(content="好了")


async def _collect(agen) -> list:
    return [event async for event in agen]


def test_second_turn_rejected_while_busy(fake_deps) -> None:
    gate = threading.Event()
    store = SessionStore(fake_deps, GatedLLM(gate))
    session = store.create("s1")

    async def scenario() -> list:
        first = asyncio.create_task(_collect(session.respond("你好")))
        for _ in range(300):
            if session.busy:
                break
            await asyncio.sleep(0.01)
        second = await _collect(session.respond("再来一轮"))
        gate.set()
        await first
        return second

    second = asyncio.run(scenario())

    assert len(second) == 1
    assert second[0].type == "error"
    assert second[0].data["code"] == "session_busy"
    store.close()


def test_two_sessions_run_independently(fake_deps) -> None:
    llm_a = FakeLLM([tool("add_symptoms", items=[{"name": "胃脘隐痛"}]), say("A")])
    llm_b = FakeLLM([tool("add_symptoms", items=[{"name": "口苦"}]), say("B")])
    store_a = _store(fake_deps, llm_a)
    store_b = _store(fake_deps, llm_b)

    async def scenario():
        await asyncio.gather(
            run_turn(store_a.create("a"), "胃隐隐作痛"),
            run_turn(store_b.create("b"), "口苦"),
        )

    asyncio.run(scenario())

    assert store_a.get("a").values()["inference"].active_ids() == {"L1-S001"}
    assert store_b.get("b").values()["inference"].active_ids() == {"L1-S003"}
    store_a.close()
    store_b.close()
