"""知识仓储协议：在线推理的唯一知识入口。

实现方可以是 Neo4j（``neo4j_repo``）或直接读发布包（``memory``）。运行期步骤只依赖
本协议，不直接触碰 driver 或知识文件。
"""

from __future__ import annotations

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

    def modifier_atoms(self) -> list[str]:
        """修饰类原子的 atom_id（诱因/时间/频次/程度/性质的变体表述）。

        导入时已压成原子上的 ``modifier`` 布尔属性：正则本身没有匹配方，
        运行期只需要「哪些原子是修饰语」这一件事。
        """
        ...

    def resolve_herb(self, name: str) -> str | None:
        """方剂书写名（含别名/炮制前缀）-> 药材规范名；未收录返回 ``None``。"""
        ...
