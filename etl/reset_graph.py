"""清空 Neo4j 整库（节点/关系/约束/索引），用于导入前重置。"""

from __future__ import annotations

import sys

from etl.import_graph import _Db, _clear
from tcm_inference.config import Settings


def main() -> int:
    settings = Settings()
    db = _Db(settings)
    try:
        before = db.scalar("MATCH (n) RETURN count(n) AS c")
        print(f"清理前节点数：{before}")
        _clear(db)
        after = db.scalar("MATCH (n) RETURN count(n) AS c")
        rels = db.scalar("MATCH ()-[r]->() RETURN count(r) AS c")
        cons = len(db.names("CALL db.constraints() YIELD name RETURN name"))
        idx = len(db.names("CALL db.indexes() YIELD name RETURN name"))
        print(f"清理后：节点 {after} / 关系 {rels} / 约束 {cons} / 索引 {idx}")
    finally:
        db.close()
    return 0 if True else 1


if __name__ == "__main__":
    sys.exit(main())
