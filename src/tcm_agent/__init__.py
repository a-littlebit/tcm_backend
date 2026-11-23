"""Agent 层：医生端会话智能体。

与 :mod:`tcm_inference` 同进程，工具直接调用后端步骤函数读写同一份
:class:`~tcm_inference.domain.state.InferenceState`：面板看到的快照就是
Agent 读写的那份状态，不存在第二份真相。
"""

from .session import Session, SessionStore
from .state import AgentState
from .view import SessionView

__all__ = ["AgentState", "Session", "SessionStore", "SessionView"]
