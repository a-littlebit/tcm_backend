"""LLM 适配层：聊天构造、结构化原子识别、古籍融合判定。"""

from .chat import LLMUnavailable, StructuredChat, build_chat

__all__ = ["LLMUnavailable", "StructuredChat", "build_chat"]
