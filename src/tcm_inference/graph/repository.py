"""知识仓储协议：在线推理的唯一知识入口。

实现方可以是 Neo4j（``neo4j_repo``）或直接读发布包（``memory``）。运行期步骤只依赖
本协议，不直接触碰 driver 或知识文件。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class KnowledgeRepository(Protocol):
    """只读知识仓储。所有方法都应是纯查询，不产生副作用。"""

    def bundle_version(self) -> str:
        """发布包版本，形如 ``2026.11.23.1``。"""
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

    def atom_groups(self) -> dict[str, list[str]]:
        """``组名 -> atom_id 列表``（判据里引用整组症状时的别名表）。"""
        ...

    def red_flags(self) -> list[dict]:
        """红旗规则列表。"""
        ...

    def formulas_for(self, syndrome_id: str) -> list[dict]:
        """该证型的指南方（``type == "汤剂"``）。"""
        ...

    def herb_records(self, names: list[str]) -> dict[str, dict]:
        """按方中书写名批量取药材记录（含别名解析）。

        返回 ``{原始名: record}``；未收录的名字不出现在结果里。
        """
        ...

    def incompatible_pairs(self, herb_names: list[str]) -> list[dict]:
        """方内两两之间的配伍禁忌（十八反 / 十九畏）。"""
        ...

    def taboo_rules(self, herb_names: list[str]) -> list[dict]:
        """禁用药与该方有交集的症状/证型/人群禁忌规则。"""
        ...

    def resolve_herb(self, name: str) -> str | None:
        """方剂书写名（含别名/炮制前缀）-> 药材规范名；未收录返回 ``None``。"""
        ...
