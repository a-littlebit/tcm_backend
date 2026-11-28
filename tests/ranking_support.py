"""排序测试共用：最小仓储 + 确定性 embedder。"""

from __future__ import annotations


class StubRepo:
    def __init__(self, atoms: dict[str, dict], modifiers: tuple[str, ...] = ()) -> None:
        self._atoms = atoms
        self._modifiers = modifiers

    def atoms(self) -> dict[str, dict]:
        return self._atoms

    def atom(self, atom_id: str) -> dict:
        return self._atoms[atom_id]

    def pattern_list(self) -> list:
        return [("", atom_id) for atom_id in self._modifiers]


class FakeEmbedder:
    """只区分"描述里有没有 烦"，够验证语义通路参与排序。"""

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [[1.0, 0.0] if "烦" in text else [0.0, 1.0] for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return [1.0, 0.0] if "烦" in text else [0.0, 1.0]


def atom(atom_id: str, name: str, definition: str = "",
         colloquial: tuple[str, ...] = ()) -> dict:
    # shortlist._atoms() 读的是记录的 id 字段，不是 dict 的 key
    return {
        "id": atom_id,
        "name": name,
        "definition": definition,
        "colloquial": list(colloquial),
    }


# 覆盖五类信号：原样命中 / 顺序命中 / 纯语义 / 纯字面 / 无信号常驻
ATOMS = {
    "L1-S001": atom("L1-S001", "胃痛", "胃部疼痛"),
    "L1-S002": atom("L1-S002", "心烦", "心中烦热", ("心里一烦",)),
    "L1-S003": atom("L1-S003", "烦躁", "烦躁不安"),
    "L1-S004": atom("L1-S004", "痛症", "胃痛之症"),
    "L1-S005": atom("L1-S005", "遇冷加重", "症状遇寒冷加重"),
}

# 单词查询：分词由模型负责，工具不切句子，所以这里不带标点。
QUERY = "心里一烦胃痛"
