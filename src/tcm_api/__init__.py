"""中医脾胃专病辅助诊疗的 HTTP 层。

只做鉴权接缝、报文校验、阶段与并发前置检查、事件透传、原始 payload 存档；
推理与 Agent 语义全部在 :mod:`tcm_inference` 与 :mod:`tcm_agent`。
"""

__version__ = "0.1.0"
