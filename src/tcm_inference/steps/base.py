"""步骤契约的共用类型：依赖注入、未就绪异常、证据读取。

步骤是纯编排：只读 :class:`Deps`，只通过返回值产生新的
:class:`~tcm_inference.domain.state.InferenceState`，不在内部持有状态。

``FollowupRequest`` / ``FormulaItem`` / ``Result`` 已移到
:mod:`tcm_inference.domain.result`：它们是写进状态的契约，必须能被 pydantic
按具体类型序列化（字段声明成 ``object`` 会在 checkpoint 里退化成 dict）。
这里重新导出，保持既有 import 路径不变。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..domain.result import (  # noqa: F401 - 兼容旧的 import 路径
    FollowupRequest,
    FormulaItem,
    Result,
)


class StepNotReady(Exception):
    """步骤前置条件不满足。``code`` 供上层映射到 HTTP 4xx / 提示语。"""

    def __init__(self, code: str, detail: str = ""):
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


@dataclass(frozen=True)
class Deps:
    """一次推理的依赖集合。

    ``repo`` 是唯一必需项；``embedder`` / ``llm`` / ``ancient`` 分别由 Task 12/13
    注入，本轮允许为 ``None``。``clock`` 预留给 audit 计时。
    """

    repo: Any
    embedder: Any = None
    llm: Any = None
    ancient: Any = None
    clock: Any = None


def symptom_hits(state: Any, repo: Any) -> list:
    """把状态里的证据转成下游算法使用的 :class:`SymptomHit`。

    证据只存 ``atom_id``，名称与来源细节在进入判据时补齐；这样状态可以
    跨进程持久化，不依赖内存里的匹配结果。

    两类证据在这里被剔除，且**不参与任何判据打分**：

    - ``status != active``：被 Agent/医生删掉的症状只留痕，不再算数；
    - 知识库里没有的原子（``L1-X-OTHER`` 伪原子及其它未知 id）：库外症状
      只用于红旗扫描，判据无法给它们打分，也不能因为查不到名称而抛错。
    """
    from ..text.types import SymptomHit

    known = repo.atoms()
    hits = []
    for ev in state.evidence.values():
        if not ev.active:
            continue
        record = known.get(ev.atom_id)
        if record is None:
            continue
        hits.append(SymptomHit(
            atom_id=ev.atom_id,
            name=record["name"],
            source=ev.source,
            confidence=ev.confidence,
            raw=ev.raw or "",
        ))
    return hits
