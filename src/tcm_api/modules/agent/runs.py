"""RunHub 的占位：Task 8 只需要它能被构造，完整实现在 Task 9。"""

from __future__ import annotations


class RunHub:
    def __init__(self, *, ttl_seconds: int = 60, max_events: int = 2000) -> None:
        self._ttl = ttl_seconds
        self._max = max_events
        self._runs: dict = {}

    def close(self) -> None:
        self._runs.clear()
