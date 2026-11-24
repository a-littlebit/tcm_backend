"""守护：同一作用域内不允许重复定义。

一期用批量脚本改代码时重复命中过四次（属性/方法/类/导入），后定义覆盖前者，
运行看不出来，但读代码的人会以为存在两套逻辑。
"""

from __future__ import annotations

import ast
import collections
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "src"


def _duplicates(names: list[str]) -> list[str]:
    return [k for k, v in collections.Counter(names).items() if v > 1]


def test_no_duplicate_class_or_function_names() -> None:
    problems: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        top = _duplicates([
            n.name for n in tree.body if isinstance(n, (ast.ClassDef, ast.FunctionDef))
        ])
        if top:
            problems.append(f"{path.name}: 模块级 {top}")
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            methods = _duplicates([
                f.name for f in node.body if isinstance(f, ast.FunctionDef)
            ])
            if methods:
                problems.append(f"{path.name}: {node.name}.{methods}")
            fields = _duplicates([
                t.target.id for t in node.body
                if isinstance(t, ast.AnnAssign) and isinstance(t.target, ast.Name)
            ])
            if fields:
                problems.append(f"{path.name}: {node.name} 字段 {fields}")
    assert problems == [], "发现重复定义：\n" + "\n".join(problems)


def test_no_duplicate_imports() -> None:
    problems: list[str] = []
    for path in SRC.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        seen = collections.Counter(
            (n.module, tuple(a.name for a in n.names))
            for n in tree.body if isinstance(n, ast.ImportFrom)
        )
        dup = [k for k, v in seen.items() if v > 1]
        if dup:
            problems.append(f"{path.name}: {dup}")
    assert problems == [], "发现重复导入：\n" + "\n".join(problems)
