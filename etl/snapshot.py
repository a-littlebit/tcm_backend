"""把发布包内的源 JSON 反规范化成确定性图行集合（纯标准库，无需 GPU / 模型 / driver）。

自原型 ``graph/export_snapshot.py`` 复制；唯一改动是知识源目录：由固定的
``ROOT/knowledge`` 改为发布包内的 ``bundle.path(...)``，其余节点/关系构造保持等价。
区别仅在不落盘（原型的 ``_write`` 写 JSONL）：这里把排序后的行直接返回，供
``etl.import_graph`` 分批 UNWIND。

确定性纪律：集合先排序、按主键排序、浮点原样搬运不重算、Meta 保留键顺序序列化。
设计见 docs/superpowers/specs/2026-11-14-neo4j-migration-design.md §8。
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
from typing import Callable, Iterable

SCHEMA_VERSION = 1

# 读取输入：快照要从中派生节点表与边表（相对发布包根目录）
SOURCES = {
    "knowledge/syndromes.json": "knowledge/syndromes.json",
    "knowledge/l1_symptoms.json": "knowledge/l1_symptoms.json",
    "knowledge/herb_properties.json": "knowledge/herb_properties.json",
    "knowledge/safety_rules.json": "knowledge/safety_rules.json",
    "knowledge/syndrome_function_map.json": "knowledge/syndrome_function_map.json",
    "knowledge/symptom_patterns.json": "knowledge/symptom_patterns.json",
    "corpus/corpus.jsonl": "corpus/corpus.jsonl",
    "index/ancient_index.json": "index/ancient_index.json",
}

# 与 etl/build_ancient_index.py::parse_composition 完全一致的切分规则。
DOSAGE_TAIL = re.compile(
    r"[\s\d\.．,，]*[0-9０-９一二三四五六七八九十百半]+[\s\.．]*"
    r"(g|G|克|千克|两|钱|分|厘|斤|升|合|枚|片|个|只|具|条|寸|ml|毫升|撮|握|斗|升许)+.*$"
)
PAREN = re.compile(r"[（(][^）)]*[）)]")
SPLIT = re.compile(r"[、，,；;。\s]+")


def parse_composition(raw: str) -> list[str]:
    text = PAREN.sub("", raw or "")
    out: list[str] = []
    for chunk in SPLIT.split(text):
        name = DOSAGE_TAIL.sub("", chunk).strip(" 　.。")
        if not name or not (2 <= len(name) <= 8) or name in out:
            continue
        out.append(name)
    return out


def sid(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def formula_id(name: str, source: str, raw: str) -> str:
    return sid(f"{name}|{source}|{raw}")


def _json(row: dict) -> str:
    return json.dumps(row, ensure_ascii=False, sort_keys=True)


def _rows(rows: Iterable[dict], key: Callable[[dict], object]) -> list[dict]:
    """按主键排序，保证导入顺序确定。"""
    return sorted(rows, key=key)


def _load_optional(bundle, rel: str):
    """可选文件：不存在就返回 None（用于已废弃的离线索引）。"""
    if not bundle.path(SOURCES[rel]).is_file():
        return None
    return _load(bundle, rel)


def _load(bundle, rel: str):
    p = bundle.path(SOURCES[rel])
    if rel.endswith(".jsonl"):
        return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]
    return json.loads(p.read_text(encoding="utf-8"))


def build(bundle) -> dict:
    """生成节点行、边行与 Meta；节点/关系构造与原型 export_snapshot.py 等价。"""
    syn = _load(bundle, "knowledge/syndromes.json")
    l1 = _load(bundle, "knowledge/l1_symptoms.json")
    herbs_doc = _load(bundle, "knowledge/herb_properties.json")
    safety = _load(bundle, "knowledge/safety_rules.json")
    fmap = _load(bundle, "knowledge/syndrome_function_map.json")
    patterns_doc = _load(bundle, "knowledge/symptom_patterns.json")
    corpus = _load(bundle, "corpus/corpus.jsonl")
    # 古籍离线索引已废弃：没有它就不产 TCM_MATCHES / TCM_CANDIDATE_FOR 边，
    # 古籍推荐改由在线向量召回承担。
    index = _load_optional(bundle, "index/ancient_index.json")

    map_by_id = {e["syndrome_id"]: e for e in fmap["syndromes"]}
    resolution: dict[str, str] = herbs_doc["name_resolution"]
    herbs: list[dict] = herbs_doc["herbs"]
    herb_names = {h["name"] for h in herbs}

    # ---- 方剂与出处 ----
    formula_by_name: dict[str, str] = {}
    formula_rows: list[dict] = []
    source_rows: dict[str, dict] = {}
    contains_rows: list[dict] = []
    sourced_rows: list[dict] = []
    unresolved = 0

    for d in corpus:
        name = d["name"]
        source = d["source"] or ""
        raw = d["composition_raw"] or ""
        fid = formula_id(name, source, raw)
        formula_by_name[name] = fid
        comp = parse_composition(raw)
        formula_rows.append({
            "formula_id": fid, "name": name,
            "function": d.get("function") or "", "composition_raw": raw,
            "composition": comp, "usage": d.get("usage") or "",
            "authority": d.get("authority"), "variants": d.get("variants"),
            "source": source,
        })
        srcid = sid(source.strip())
        source_rows.setdefault(srcid, {"source_id": srcid, "name": source,
                                       "kind": _source_kind(source)})
        sourced_rows.append({"formula_id": fid, "source_id": srcid})
        for h in comp:
            # 方剂书写名（炙甘草/姜半夏）先归一到 Herb 规范名，否则导入时
            # MATCH (h:TCM_Herb {name:...}) 匹配不到，14.5 万条边会大面积丢失。
            canon = resolution.get(h, h)
            if canon not in herb_names:
                # 未收录写法多数是 composition_raw 里混入的说明文字被切分出来的
                # 噪声（如「①熏洗方：五味」「《千金翼》有杏仁」），不建占位节点，
                # 避免把 1.3 万个垃圾词灌进图谱；丢弃数量记入结果以便核查。
                unresolved += 1
                continue
            contains_rows.append({"formula_id": fid, "herb_name": canon, "raw_name": h})

    # ---- 药材：自带别名 ∪ name_resolution 映射键 ----
    aliases_by_herb: dict[str, set[str]] = {h["name"]: set(h.get("aliases") or [])
                                            for h in herbs}
    for alias, canon in resolution.items():
        if canon in aliases_by_herb:
            aliases_by_herb[canon].add(alias)

    # 妊娠清单里可能出现「制川乌」「制草乌」这类炮制写法，先归一到药材规范名，
    # 否则节点上永远挂不上。
    preg_forbidden = {resolution.get(h, h) for h in safety["pregnancy"]["forbidden"]["herbs"]}
    preg_caution = {resolution.get(h, h) for h in safety["pregnancy"]["caution"]["herbs"]}
    processing = (safety.get("toxicity_policy") or {}).get("special_processing") or {}

    herb_rows = []
    for h in herbs:
        row = {k: v for k, v in h.items() if k != "aliases"}
        row["aliases"] = sorted(aliases_by_herb[h["name"]])
        row["pregnancy"] = ("forbidden" if h["name"] in preg_forbidden
                            else "caution" if h["name"] in preg_caution else None)
        row["processing"] = processing.get(h["name"])
        herb_rows.append(row)

    # ---- 证型 / 原子 / 指南方 ----
    syndrome_rows = []
    for s in syn["syndromes"]:
        m = map_by_id[s["id"]]
        syndrome_rows.append({
            "syndrome_id": s["id"], "name": s["name"],
            "treatment_principle": s["treatment_principle"],
            "primary": s["primary"], "secondary": s["secondary"],
            "tongue": s["tongue"], "pulse": s["pulse"],
            # Neo4j 属性不支持嵌套 map，与 primary/secondary 一样存 JSON 文本。
            "sources": json.dumps(s.get("sources") or [], ensure_ascii=False),
            "treatment": m["treatment"], "manifestations": m["manifestations"],
            "anchors": m["anchors"], "exclude": m.get("exclude", []),
            # 少数证型对通用门槛有覆盖（S-09 原文只列 1 项主症），
            # 不落节点的话 Neo4j 仓会退回默认门槛，与内存仓判定不一致。
            "gate": json.dumps(s["gate"], ensure_ascii=False) if s.get("gate") else None,
        })

    # 修饰类原子：L1 自带 patterns 的 + symptom_patterns 补充到的。运行期只需要
    # 「哪些原子是修饰语」这一个事实，正则本身没有匹配方，所以在导入时压成一个布尔
    # 属性落到原子上，不再把整份正则表存进 Meta。
    modifier_ids = {a["id"] for a in l1["symptoms"] if a.get("patterns")}
    modifier_ids |= {p["atom"] for p in patterns_doc.get("patterns") or []}

    atom_rows = []
    for ordinal, a in enumerate(l1["symptoms"]):
        row = {k: v for k, v in a.items() if k != "id"}
        row["atom_id"] = a["id"]
        row["modifier"] = a["id"] in modifier_ids
        # Neo4j 的 MATCH 不保证顺序；短清单按「KB 顺序」输出，必须显式排序。
        row["ordinal"] = ordinal
        atom_rows.append(row)

    known_atoms = {a["id"] for a in l1["symptoms"]}
    criterion_rows = []
    guide_rows = []
    recommend_rows = []
    for s in syn["syndromes"]:
        for tier in ("primary", "secondary"):
            for crit in s[tier]:
                atoms = [alt["atom"] for alt in (crit.get("alternatives") or [])
                         if "atom" in alt and alt["atom"] in known_atoms]
                atoms += [m["atom"] for m in (crit.get("modifiers") or [])
                          if "atom" in m and m["atom"] in known_atoms]
                for aid in dict.fromkeys(atoms):
                    criterion_rows.append({
                        "syndrome_id": s["id"], "atom_id": aid,
                        "no": crit["no"], "tier": tier,
                        "alternatives": crit.get("alternatives") or [],
                        "modifiers": crit.get("modifiers") or [],
                        "src": crit.get("src", ""),
                    })
        for f_idx, f in enumerate(s["formulas"]):
            if f.get("type") != "汤剂":
                continue
            comp_raw = f.get("composition")
            if isinstance(comp_raw, str):
                try:
                    comp = list(ast.literal_eval(comp_raw))
                except (ValueError, SyntaxError):
                    comp = parse_composition(comp_raw)
            else:
                comp = list(comp_raw or [])
            gfid = sid(f"{s['id']}|{f['name']}")
            guide_rows.append({
                "gf_id": gfid, "syndrome_id": s["id"], "name": f["name"],
                # type 供 formulas_for 的 WHERE 过滤；modifications 是嵌套 list，
                # 与 sources 同理序列化成 JSON 文本。
                "type": f.get("type", ""),
                # 指方顺序决定同证据等级时的首选（附子理中汤 vs 四君子汤），
                # 不能依赖 MERGE 的存储顺序。
                "ordinal": f_idx,
                "modifications": json.dumps(f.get("modifications") or [], ensure_ascii=False),
                "safety_note": f.get("safety_note", ""),
                "src": f.get("src", ""),
                "evidence": f.get("evidence", ""), "strength": f.get("strength", ""),
                "enabled": str(f.get("enabled", "True")),
                "composition": comp, "dosage": f.get("dosage", ""),
                "course": f.get("course", ""),
            })
            recommend_rows.append({"syndrome_id": s["id"], "gf_id": gfid})

    # ---- 证型 -> 古籍候选（MATCHES，分数原样搬运）----
    matches_rows = []      # 强映射（evidence >= STRONG_MIN）→ TCM_MATCHES
    cand_rows = []        # 候选池成员 → TCM_CANDIDATE_FOR
    missing: list[str] = []
    for sid_, entry in ((index or {}).get("syndromes") or {}).items():
        for rank, c in enumerate(entry["candidates"], 1):
            fid = formula_by_name.get(c["name"])
            if fid is None:
                missing.append(c["name"])
                continue
            sc = c["scores"]
            row = {
                "syndrome_id": sid_, "formula_id": fid, "rank": rank,
                "sem": sc["sem"], "lex": sc["lex"], "comp": sc["comp"],
                "auth": sc["auth"], "total": c["total"],
                "reasons": c["reasons"], "name": c["name"],
                "function": c.get("function", ""), "composition": c.get("composition", []),
                "source": c.get("source", ""), "usage": c.get("usage", ""),
                "authority": c.get("authority"),
                "strong": bool(c.get("strong")),
                # evidence = 词面 + 组成的证据分，落到边上后查询侧可按阈值动态分级，
                # 不必只靠 strong 布尔这一刀。
                "evidence": (c.get("scores") or {}).get("evidence"),
            }
            (matches_rows if row["strong"] else cand_rows).append(row)

    if missing:
        raise RuntimeError(f"索引候选中 {len(missing)} 首不在语料，例：{missing[:3]}")

    # ---- 禁忌关系 ----
    incompat_rows = []
    antagon_rows = []
    for key, bucket in (("incompatibility_18", incompat_rows),
                        ("antagonism_19", antagon_rows)):
        for pair in safety[key]["pairs"]:
            for a in pair.get("a") or []:
                for b in pair.get("b") or []:
                    bucket.append({
                        "herb_a": a, "herb_b": b, "rule_id": pair.get("id", ""),
                        "note": pair.get("note", ""), "group": pair.get("group", ""),
                    })

    # ---- 禁忌规则 / 红线 / 原子组 ----
    taboo_rows: list[dict] = []
    forbids_rows: list[dict] = []
    triggered_atom_rows: list[dict] = []
    triggered_syndrome_rows: list[dict] = []
    for rule in safety["symptom_taboo"]["rules"]:
        taboo_rows.append({
            "rule_id": rule["id"],
            "trigger_type": rule["trigger_type"],
            "normalized": rule.get("normalized") or [],
            "rationale": rule.get("rationale", ""),
            # 妊娠由 pregnancy 的独立清单取代，写在数据里而不是代码常量
            "superseded_by": "pregnancy" if rule["id"] == "TB-11" else None,
        })
        for herb in rule.get("herbs") or []:
            forbids_rows.append({"rule_id": rule["id"], "herb": herb})
        for atom_id in rule.get("l1_ids") or []:
            triggered_atom_rows.append({"rule_id": rule["id"], "atom_id": atom_id})
        for sid_ in rule.get("syndrome_ids") or []:
            triggered_syndrome_rows.append({"rule_id": rule["id"], "syndrome_id": sid_})

    red_flag_rows = [
        {"rule_id": rf["id"], "text": rf["text"], "action": rf["action"],
         "keywords": rf.get("keywords") or [], "interrupt": bool(rf.get("interrupt", True)),
         # 排除短语（如「五心烦热」不算发热）是规则知识，必须随节点走
         "except": rf.get("except") or [], "src": rf.get("src", "")}
        for rf in syn.get("red_flags") or []
    ]

    group_rows = []
    groups_rows = []
    for group_id, g in (syn.get("groups") or {}).items():
        group_rows.append({"group_id": group_id, "note": g.get("note", "")})
        for atom_id in g.get("atoms") or []:
            if atom_id in known_atoms:
                groups_rows.append({"group_id": group_id, "atom_id": atom_id})

    # ---- Meta：只剩版本号（由 import_graph 最后写入），知识全部由图提供 ----
    # 删掉 l1/syndromes/safety/herbs 四份 payload 前已逐项确认落点：
    # - l1 -> TCM_Atom 节点（含 modifier / ordinal），见 atom_rows；
    # - syndromes -> TCM_Syndrome（含 primary/secondary/tongue/pulse/sources/gate）
    #   + TCM_HAS_CRITERION 边 + TCM_GuideFormula 节点与 TCM_RECOMMENDS 边；
    # - safety -> TCM_TabooRule / TCM_RedFlag / TCM_AtomGroup 节点，
    #   TCM_FORBIDS / TCM_TRIGGERED_BY / TCM_GROUPS / TCM_INCOMPATIBLE_WITH /
    #   TCM_ANTAGONIZES 边，以及 Herb 上的 pregnancy / processing 属性；
    # - herbs -> TCM_Herb（15 个字段 + aliases + pregnancy + processing）。
    meta_rows: list[dict] = []

    nodes = {
        "syndrome": _rows(syndrome_rows, lambda r: r["syndrome_id"]),
        "atom": _rows(atom_rows, lambda r: r["atom_id"]),
        "herb": _rows(herb_rows, lambda r: r["name"]),
        "formula": _rows(formula_rows, lambda r: r["formula_id"]),
        "source": _rows(source_rows.values(), lambda r: r["source_id"]),
        "guide_formula": _rows(guide_rows, lambda r: r["gf_id"]),
        "taboo_rule": _rows(taboo_rows, lambda r: r["rule_id"]),
        "red_flag": _rows(red_flag_rows, lambda r: r["rule_id"]),
        "atom_group": _rows(group_rows, lambda r: r["group_id"]),
        "meta": _rows(meta_rows, lambda r: r["key"]),
    }
    edges = {
        "contains": _rows(contains_rows, lambda r: (r["formula_id"], r["herb_name"])),
        "sourced_from": _rows(sourced_rows, lambda r: r["formula_id"]),
        "matches": _rows(matches_rows, lambda r: (r["syndrome_id"], r["rank"])),
        "candidates": _rows(cand_rows, lambda r: (r["syndrome_id"], r["rank"])),
        "criterion": _rows(criterion_rows,
                           lambda r: (r["syndrome_id"], r["tier"], r["no"], r["atom_id"])),
        "recommends": _rows(recommend_rows, lambda r: (r["syndrome_id"], r["gf_id"])),
        "incompatible": _rows(incompat_rows,
                              lambda r: (r["rule_id"], r["herb_a"], r["herb_b"])),
        "antagonizes": _rows(antagon_rows,
                             lambda r: (r["rule_id"], r["herb_a"], r["herb_b"])),
        "forbids": _rows(forbids_rows, lambda r: (r["rule_id"], r["herb"])),
        "triggered_atom": _rows(triggered_atom_rows, lambda r: (r["rule_id"], r["atom_id"])),
        "triggered_syndrome": _rows(
            triggered_syndrome_rows, lambda r: (r["rule_id"], r["syndrome_id"])),
        "groups": _rows(groups_rows, lambda r: (r["group_id"], r["atom_id"])),
    }

    return {
        "nodes": nodes,
        "edges": edges,
        "stats": {
            "syndrome": len(nodes["syndrome"]),
            "atom": len(nodes["atom"]),
            "herb": len(nodes["herb"]),
            "formula": len(nodes["formula"]),
            "source": len(nodes["source"]),
            "guide_formula": len(nodes["guide_formula"]),
            "taboo_rule": len(nodes["taboo_rule"]),
            "red_flag": len(nodes["red_flag"]),
            "atom_group": len(nodes["atom_group"]),
            "meta": len(nodes["meta"]),
            "contains": len(edges["contains"]),
            "sourced_from": len(edges["sourced_from"]),
            "matches": len(edges["matches"]),
            "candidates": len(edges["candidates"]),
            "criterion": len(edges["criterion"]),
            "recommends": len(edges["recommends"]),
            "incompatible": len(edges["incompatible"]),
            "antagonizes": len(edges["antagonizes"]),
            "forbids": len(edges["forbids"]),
            "triggered_atom": len(edges["triggered_atom"]),
            "triggered_syndrome": len(edges["triggered_syndrome"]),
            "groups": len(edges["groups"]),
            "alias_count": len(resolution),
            "contains_unresolved": unresolved,
        },
    }


def _source_kind(source: str) -> str:
    if "药典" in source:
        return "药典"
    if source.startswith("《"):
        return "典籍/方书"
    if "方" in source:
        return "个人经验方"
    return "其他"
