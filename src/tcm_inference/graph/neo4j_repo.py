"""Neo4j 知识仓储：启动一次拉回 8 份 Meta，运行期只在内存查索引。

设计见设计文档 §5：词表不拆成节点，整份 payload 一次读取后本地建索引；只有
``resolve_herb`` 走按需 Cypher（13k 别名不预载）。

本机 Neo4j 4.2.1 注意事项：只协商到 Bolt 3，``session(database=...)`` 会抛
``ConfigurationError``，因此固定用默认 ``session()``；且旧格式 bookmark 在同一
session 连跑会触发 ``InvalidBookmark``，所以每条语句独立开 session。
"""

from __future__ import annotations

import json
import re
from functools import cached_property

from neo4j import GraphDatabase

from tcm_inference.config import Settings

from .repository import build_pattern_list, build_term_index

# 运行期必需的知识 Meta；另需一条 ``bundle_version``。
META_KEYS = (
    "l1",
    "syndromes",
    "safety",
    "herbs",
    "expansions",
    "patterns",
    "function_map",
    "treatment_lexemes",
)

META_QUERY = "MATCH (m:TCM_Meta) RETURN m.key AS key, m.payload AS payload"

RESOLVE_HERB_QUERY = """
    MATCH (h:TCM_Herb)
    WHERE h.name = $name OR $name IN coalesce(h.aliases, [])
    RETURN h.name AS name
    LIMIT 1
"""


class Neo4jRepository:
    """``KnowledgeRepository`` 的图谱实现。"""

    def __init__(self, settings: Settings):
        self._driver = GraphDatabase.driver(
            settings.neo4j_uri,
            auth=(settings.neo4j_user, settings.neo4j_password),
        )
        try:
            meta, version = self._load_meta()
        except Exception:
            self._driver.close()
            raise
        self._meta = meta
        self._bundle_version = version

    # ---- 连接与读取 ----
    def close(self) -> None:
        self._driver.close()

    def _read(self, query: str, **params) -> list:
        # 每条语句独立 session：规避 4.2.1 旧 bookmark 在同 session 复用报错。
        with self._driver.session() as session:
            return list(session.run(query, **params))

    def _load_meta(self) -> tuple[dict[str, dict], str]:
        rows = self._read(META_QUERY)
        raw = {r["key"]: r["payload"] for r in rows}

        missing = set(META_KEYS) - raw.keys()
        if missing:
            raise RuntimeError(f"图谱 TCM_Meta 缺少 {sorted(missing)}，请先导入发布包")
        if "bundle_version" not in raw:
            raise RuntimeError("图谱缺少 TCM_Meta(key='bundle_version')，请先导入发布包")

        meta = {key: json.loads(raw[key]) for key in META_KEYS}
        version = json.loads(raw["bundle_version"]).get("version")
        if not version:
            raise RuntimeError("TCM_Meta(bundle_version).payload 缺少 version")
        return meta, str(version)

    # ---- Meta 与文档 ----
    def meta(self, key: str) -> dict:
        try:
            return self._meta[key]
        except KeyError:
            raise KeyError(f"未知的 Meta key: {key!r}") from None

    @property
    def driver(self) -> Any:
        """底层 driver，仅供图谱预览复用；运行期推理一律走内存索引。"""
        return self._driver

    def bundle_version(self) -> str:
        return self._bundle_version

    def l1(self) -> dict:
        return self.meta("l1")

    def syndromes(self) -> list[dict]:
        return self.meta("syndromes")["syndromes"]

    def syndrome(self, syndrome_id: str) -> dict:
        try:
            return self._syndrome_index[syndrome_id]
        except KeyError:
            raise KeyError(f"未知证型: {syndrome_id!r}") from None

    def atoms(self) -> dict[str, dict]:
        return self._atom_index

    def atom(self, atom_id: str) -> dict:
        try:
            return self._atom_index[atom_id]
        except KeyError:
            raise KeyError(f"未知原子: {atom_id!r}") from None

    def formulas_for(self, syndrome_id: str) -> list[dict]:
        # 指南方就是 syndromes payload 里的汤剂条目，与导入图谱的 GuideFormula 一致。
        return [
            f for f in self.syndrome(syndrome_id).get("formulas") or []
            if f.get("type") == "汤剂"
        ]

    def herbs(self) -> dict:
        return self.meta("herbs")

    def safety(self) -> dict:
        return self.meta("safety")

    def expansions(self) -> dict[str, list[str]]:
        return self.meta("expansions").get("atoms") or {}

    def patterns(self) -> list[dict]:
        return self.meta("patterns").get("patterns") or []

    def function_map(self) -> dict:
        return self.meta("function_map")

    def treatment_lexemes(self) -> dict:
        return self.meta("treatment_lexemes")

    # ---- 索引 ----
    @cached_property
    def _syndrome_index(self) -> dict[str, dict]:
        return {s["id"]: s for s in self.syndromes()}

    @cached_property
    def _atom_index(self) -> dict[str, dict]:
        return {a["id"]: a for a in self.l1()["symptoms"]}

    @cached_property
    def _term_index(self) -> dict[str, list[tuple[str, float]]]:
        return build_term_index(self.l1(), self.expansions())

    @cached_property
    def _pattern_list(self) -> list[tuple[re.Pattern[str], str]]:
        return build_pattern_list(self.l1(), self.patterns())

    def term_index(self) -> dict[str, list[tuple[str, float]]]:
        return self._term_index

    def pattern_list(self) -> list[tuple[re.Pattern[str], str]]:
        return self._pattern_list

    # ---- 药材归一（按需 Cypher）----
    def resolve_herb(self, name: str) -> str | None:
        rows = self._read(RESOLVE_HERB_QUERY, name=name)
        return rows[0]["name"] if rows else None
