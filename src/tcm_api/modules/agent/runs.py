"""RunHub：把「跑一轮」与「看这一轮」解耦。

一轮对话跑在后台任务里，事件先写进本轮缓冲再广播给所有订阅者。HTTP 连接只是
订阅者，因此刷新后重新挂上同一轮即可补齐，不需要轮询，也不会因为客户端断开
而中断工具调用。

单进程内存结构：部署必须 ``--workers 1``（见设计文档 §9）。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from tcm_agent import events


@dataclass
class Run:
    run_id: str
    session_id: str
    turn: int
    events: list[events.Event] = field(default_factory=list)
    subscribers: list[asyncio.Queue] = field(default_factory=list)
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None


class RunHub:
    def __init__(self, *, ttl_seconds: int = 60, max_events: int = 2000) -> None:
        self._ttl = ttl_seconds
        self._max = max_events
        self._runs: dict[str, Run] = {}

    # ---- 查询 ----

    def current(self, session_id: str) -> Run | None:
        """最近一轮（含已结束、仍在缓冲期内的）。补看用这个。"""
        return self._runs.get(session_id)

    def active(self, session_id: str) -> Run | None:
        """正在跑的一轮。并发判定与 ``session_busy`` 用这个。"""
        run = self._runs.get(session_id)
        return run if run is not None and not run.finished.is_set() else None

    # ---- 启动 ----

    def start(self, session_id: str, turn: int, source: AsyncIterator) -> Run:
        run = Run(run_id=uuid.uuid4().hex, session_id=session_id, turn=turn)
        self._runs[session_id] = run
        run.task = asyncio.get_running_loop().create_task(self._pump(run, source))
        return run

    async def _pump(self, run: Run, source: AsyncIterator) -> None:
        try:
            async for event in source:
                self._publish(run, event)
        except asyncio.CancelledError:  # 进程退出
            raise
        except Exception as exc:  # 图内异常：保留已写状态，让前端能恢复
            self._publish(
                run,
                events.error("internal", f"{type(exc).__name__}: {exc}"),
            )
        finally:
            if not any(e.type == "done" for e in run.events):
                self._publish(run, events.done())
            run.finished.set()
            for queue in list(run.subscribers):
                queue.put_nowait(None)
            asyncio.get_running_loop().call_later(self._ttl, self._retire, run)

    def _publish(self, run: Run, event: events.Event) -> None:
        run.events.append(event)
        if len(run.events) > self._max:
            del run.events[: len(run.events) - self._max]
        for queue in list(run.subscribers):
            queue.put_nowait(event)

    def _retire(self, run: Run) -> None:
        if self._runs.get(run.session_id) is run and run.finished.is_set():
            self._runs.pop(run.session_id, None)

    # ---- 订阅 ----

    async def subscribe(self, run: Run, *, from_begin: bool = True) -> AsyncIterator:
        """先补发缓冲，再接实时；轮结束后自然退出。"""
        queue: asyncio.Queue = asyncio.Queue()
        buffered = list(run.events) if from_begin else []
        run.subscribers.append(queue)
        try:
            for event in buffered:
                yield event
            if run.finished.is_set():
                return
            while True:
                item: Any = await queue.get()
                if item is None:
                    return
                yield item
        finally:
            if queue in run.subscribers:
                run.subscribers.remove(queue)

    def close(self) -> None:
        for run in list(self._runs.values()):
            if run.task is not None and not run.task.done():
                run.task.cancel()
        self._runs.clear()
