"""知识仓储协议：在线推理的唯一知识入口。

两种实现共用本模块的索引构造规则（与原型 ``agent/store.py`` 等价）：

- :func:`build_term_index`：正名 1.0、口语/扩词 0.95、L2 术语 0.8，同词按置信度降序；
- :func:`build_pattern_list`：L1 ``patterns`` 与发布包 ``symptom_patterns`` 一起编译成正则。

实现方可以是 Neo4j（``neo4j_repo``）或直接读发布包（``memory``）。运行期步骤只依赖
本协议，不直接触碰 driver 或知识文件。
"""

from __future__ import annotations

import re
from typing import Protocol, runtime_checkable


@runtime_checkable
class KnowledgeRepository(Protocol):
    """只读知识仓储。所有方法都应是纯查询，不产生副作用。"""

    def meta(self, key: str) -> dict:
        """返回某份 ``TCM_Meta`` 的解析结果（原始知识文档）。"""
        ...

    def bundle_version(self) -> str:
        """发布包版本，形如 ``2026.11.23.1``。"""
        ...

    def l1(self) -> dict:
        """L1 原子表原始文档（``symptoms`` 列表在 ``l1()["symptoms"]``）。"""
        ...

    def syndromes(self) -> list[dict]:
        """证型列表。"""
        ...

    def syndrome(self, syndrome_id: str) -> dict:
        """按 ``S-xx`` 取证型；不存在抛 ``KeyError``。"""
        ...

    def atoms(self) -> dict[str, dict]:
        """``atom_id -> 原子记录`` 的索引。"""
        ...

    def atom(self, atom_id: str) -> dict:
        """按 ``L1-Sxxx`` 取原子；不存在抛 ``KeyError``。"""
        ...

    def formulas_for(self, syndrome_id: str) -> list[dict]:
        """该证型的指南方（``type == "汤剂"``），来自 syndromes payload。"""
        ...

    def herbs(self) -> dict:
        """药材文档（``herbs`` 列表在 ``herbs()["herbs"]``）。"""
        ...

    def safety(self) -> dict:
        """安全规则文档。"""
        ...

    def expansions(self) -> dict[str, list[str]]:
        """口语扩词：``atom_id -> [term, ...]``。"""
        ...

    def patterns(self) -> list[dict]:
        """补充正则模式原始条目（``atom`` / ``regex`` / ``why``）。"""
        ...

    def function_map(self) -> dict:
        """证型 -> 功效/锚点映射文档。"""
        ...

    def treatment_lexemes(self) -> dict:
        """治法语素表文档。"""
        ...

    def term_index(self) -> dict[str, list[tuple[str, float]]]:
        """``term -> [(atom_id, confidence)]``，同词按置信度降序。"""
        ...

    def pattern_list(self) -> list[tuple[re.Pattern[str], str]]:
        """``(已编译正则, atom_id)``，来自 L1 ``patterns`` 与补充模式。"""
        ...

    def resolve_herb(self, name: str) -> str | None:
        """方剂书写名（含别名/炮制前缀）-> 药材规范名；未收录返回 ``None``。"""
        ...


def build_term_index(
    l1: dict, expansions: dict[str, list[str]]
) -> dict[str, list[tuple[str, float]]]:
    """按原型 ``Knowledge.term_index`` 规则构造词表。

    单字词噪声过大不收录；同名同原子的重复项只留一条。
    """
    idx: dict[str, list[tuple[str, float]]] = {}
    known = {s["id"] for s in l1["symptoms"]}

    def add(term: str, atom_id: str, conf: float) -> None:
        if not term or len(term) < 2:
            return
        bucket = idx.setdefault(term, [])
        if (atom_id, conf) not in bucket:
            bucket.append((atom_id, conf))

    for s in l1["symptoms"]:
        add(s["name"], s["id"], 1.0)
        for c in s.get("colloquial") or []:
            add(c, s["id"], 0.95)
        for m in s.get("l2_matches") or []:
            add(m["term"], s["id"], 0.8)
            add(m["name"], s["id"], 0.8)

    for atom_id, extra in expansions.items():
        if atom_id not in known:
            raise KeyError(f"colloquial_expansions 里的 {atom_id} 不在 L1 原子表中")
        for term in extra:
            add(term, atom_id, 0.95)

    for bucket in idx.values():
        bucket.sort(key=lambda x: -x[1])
    return idx


def build_pattern_list(
    l1: dict, patterns: list[dict]
) -> list[tuple[re.Pattern[str], str]]:
    """编译 L1 ``patterns`` 与补充模式，顺序与原型的 ``pattern_index`` 一致。"""
    known = {s["id"] for s in l1["symptoms"]}
    out: list[tuple[re.Pattern[str], str]] = []
    for s in l1["symptoms"]:
        for p in s.get("patterns") or []:
            out.append((re.compile(p), s["id"]))
    for item in patterns:
        if item["atom"] not in known:
            raise KeyError(f"symptom_patterns 里的 {item['atom']} 不在 L1 原子表中")
        out.append((re.compile(item["regex"]), item["atom"]))
    return out
