"""LangGraph 装配：``context → agent → tools → agent …``。

三条结构性约束：

- **模型只看得到当前阶段的工具**：每次进 ``agent`` 都按 stage 重新
  ``bind_tools``，模型没有「不该出现」的选项可点；
- **工具执行也按 stage 复核**：模型可能沿用历史里的旧工具名，``tools`` 节点
  逐个复核并回结构化错误，不会因为绑定过一次就放行；
- **状态只有一条写路径**：工具返回的 ``update`` 在这里合并回
  ``inference/version``，别的节点一律只读。
"""

from __future__ import annotations

import json
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langgraph.graph import END, START, StateGraph

from tcm_inference.domain.state import Stage

from .prompts import SYSTEM_PROMPT, render_context
from .state import AgentState, FROZEN_STAGES, tools_for
from .tools import ToolOutcome, ToolSpec, run_tool
from .tools.base import ToolError, failure, frozen_error

MAX_TOOL_ROUNDS = 12


def _writer():
    """自定义事件写入器；不在流式上下文里时退化成空操作。"""
    try:
        from langgraph.config import get_stream_writer

        return get_stream_writer()
    except Exception:  # pragma: no cover - 非流式调用（invoke/单测）
        return lambda _payload: None


def _args_summary(args: Any, limit: int = 120) -> str:
    try:
        text = json.dumps(args, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(args)
    return text if len(text) <= limit else text[:limit] + "…"


def _content_text(message: Any) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, list):
        return "".join(
            part.get("text", "") for part in content if isinstance(part, dict)
        )
    return str(content or "")


def _to_message(chunk: Any) -> AIMessage:
    """把流式分片合成一条可入库的 ``AIMessage``。"""
    calls = [
        {"name": call.get("name", ""), "args": call.get("args") or {}, "id": call.get("id") or ""}
        for call in (getattr(chunk, "tool_calls", None) or [])
    ]
    message = AIMessage(content=_content_text(chunk), tool_calls=calls)
    if getattr(chunk, "id", None):
        message.id = chunk.id
    return message


def call_model(model: Any, messages: list, writer) -> AIMessage:
    """调模型；能流就边流边发 ``message_delta``，不能流就整段发一次。

    不依赖回调管道：LangGraph 的 ``messages`` 流模式要靠 chat model 内部上报
    token 事件，``invoke`` 路径上拿不到。这里直接 ``stream()`` 聚合，测试里的
    假模型没有 ``stream`` 就走 ``invoke``，两条路都能出 ``message_delta``。
    """
    stream = getattr(model, "stream", None)
    if callable(stream):
        merged = None
        for chunk in stream(messages):
            merged = chunk if merged is None else merged + chunk
            text = _content_text(chunk)
            if text:
                writer({"type": "message_delta", "text": text})
        if merged is not None:
            return _to_message(merged)

    reply = model.invoke(messages)
    text = _content_text(reply)
    if text:
        writer({"type": "message_delta", "text": text})
    return reply


def _run_user_id() -> str:
    """当前执行上下文里的用户 id；非图内调用（单测直调节点）返回空串。

    用运行时 config 而不是节点形参：本模块开了 ``from __future__ import annotations``，
    LangGraph 的签名反射拿到的是字符串注解，会把 ``config`` 形参当成类型不符而跳过。
    """
    try:
        from langgraph.config import get_config

        configurable = (get_config() or {}).get("configurable") or {}
        return str(configurable.get("user_id") or "")
    except Exception:  # pragma: no cover - 不在图执行上下文
        return ""


def build_graph(
    deps,
    llm,
    registry: dict[str, ToolSpec] | None = None,
    checkpointer=None,
    *,
    llm_for=None,
):
    """``llm`` 需支持 ``bind_tools(list[openai_tool])`` 与 ``invoke(messages)``。

    ``llm_for`` 用于「每个用户用自己的大模型配置」：给了它就不再固定用 ``llm``，
    而是每轮按 ``config.configurable.user_id`` 解析。解析失败（没配 key）抛
    :class:`~tcm_inference.llm.chat.LLMUnavailable`，由会话层翻译成 error 事件。
    """
    if registry is None:
        from .tools import build_registry

        registry = build_registry(deps)

    def resolve_model():
        if llm_for is None:
            return llm
        model = llm_for(_run_user_id() or None)
        if model is None:
            from tcm_inference.llm.chat import LLMUnavailable

            raise LLMUnavailable("未配置大模型 API")
        return model

    def context_node(state: AgentState) -> dict:
        turn = int(state.get("turn") or 0) + 1
        _writer()({"type": "turn_started", "turn": turn})
        update: dict = {"turn": turn, "active_run": None}
        # 档案是结构化输入：API 层每轮覆盖 channel，这里折进 inference，
        # 之后红旗与禁忌都从 ``inference.profile`` 读，图内无需再碰 payload。
        profile = state.get("profile")
        if profile is not None:
            update["inference"] = state["inference"].model_copy(
                update={"profile": profile}
            )
        return update

    def agent_node(state: AgentState) -> dict:
        stage = state["inference"].stage
        specs = [
            registry[name].openai_schema()
            for name in tools_for(stage)
            if name in registry
        ]
        base = resolve_model()
        model = base.bind_tools(specs) if specs else base

        # 上下文放消息列表末尾：SYSTEM_PROMPT 与历史消息构成稳定前缀，每次调用
        # 只新增「工具结果 + 新快照」，provider 的 prefix cache 才能命中。
        # 放在第 2 位时快照每次调用都变，从第 2 个 token 起前缀就分叉。
        messages = [SystemMessage(content=SYSTEM_PROMPT)]
        messages.extend(state["messages"])
        messages.append(SystemMessage(content=render_context(state["inference"], deps)))
        reply = call_model(model, messages, _writer())
        pending = [call.get("name", "") for call in (getattr(reply, "tool_calls", None) or [])]
        return {
            "messages": [reply],
            "active_run": pending[0] if pending else None,
        }

    def tools_node(state: AgentState) -> dict:
        last = state["messages"][-1]
        writer = _writer()
        current: dict = dict(state)
        outputs: list[ToolMessage] = []

        for call in getattr(last, "tool_calls", None) or []:
            name = str(call.get("name") or "")
            args = call.get("args") or {}
            writer({
                "type": "tool_call",
                "name": name,
                "args_summary": _args_summary(args),
            })

            outcome = _dispatch(registry, name, current, args)

            if outcome.update:
                current.update(outcome.update)
            outputs.append(ToolMessage(
                content=outcome.message,
                tool_call_id=str(call.get("id") or ""),
                name=name,
            ))
            writer({
                "type": "tool_result",
                "name": name,
                "summary": outcome.summary,
                "ok": outcome.ok,
            })

        result: dict = {"messages": outputs, "active_run": None}
        for key in ("inference", "version", "emr"):
            if current.get(key) is not state.get(key):
                result[key] = current[key]
        return result

    def route(state: AgentState) -> str:
        messages = state["messages"]
        if not messages:
            return END
        return "tools" if getattr(messages[-1], "tool_calls", None) else END

    graph = StateGraph(AgentState)
    graph.add_node("context", context_node)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tools_node)
    graph.add_edge(START, "context")
    graph.add_edge("context", "agent")
    graph.add_conditional_edges("agent", route, {"tools": "tools", END: END})
    graph.add_edge("tools", "agent")
    return graph.compile(checkpointer=checkpointer)


def _dispatch(
    registry: dict[str, ToolSpec], name: str, state: dict, args: dict
) -> ToolOutcome:
    """执行一次工具调用，所有拒绝路径都回结构化信封。"""
    stage: Stage = state["inference"].stage
    spec = registry.get(name)
    if spec is None:
        return failure(state, ToolError("unknown_tool", f"没有名为 {name} 的工具"))
    # 冻结优先于「没绑定」：会话中断/结束时，模型需要知道原因是冻结，
    # 而不是「这个阶段恰好没这个工具」，否则它会换个工具继续试。
    if stage in FROZEN_STAGES:
        return failure(state, frozen_error(stage))
    if name not in tools_for(stage):
        return failure(
            state,
            ToolError("step_not_ready", f"{name} 在 {stage.value} 阶段不可用"),
        )

    try:
        parsed = spec.args_model.model_validate(args)
    except Exception as exc:  # pydantic ValidationError
        return failure(
            state,
            ToolError("invalid_arguments", f"参数不符合 {name} 的契约：{exc}"),
        )
    return run_tool(spec, state, parsed)
