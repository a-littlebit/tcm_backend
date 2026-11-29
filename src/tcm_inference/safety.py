"""安全校验。

四道检查按 ``safety_rules.check_order`` 执行：红旗 → 人口学 → 配伍禁忌 → 毒性 →
症状/证型禁忌。命中即产出原因；最终 ``action`` 决定是照常输出、切备选方，还是不出方。

本模块为纯函数，不做 I/O，不依赖 LLM；所有规则数据来自
:class:`KnowledgeRepository` 的 ``meta("safety")`` / ``herbs()`` / ``syndromes()``。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from .domain.profile import PatientProfile
from .domain.result import SafetyReport
from .graph.repository import KnowledgeRepository

__all__ = ["PatientProfile", "RedFlag", "check_formula", "check_red_flags"]

# 人口学关键词，用于既往史/状态的模糊匹配
_DEMO_KEYS = {
    "妊娠": "pregnant",
    "怀孕": "pregnant",
    "孕妇": "pregnant",
    "哺乳": "lactating",
    "喂奶": "lactating",
    "月经": "menstruating",
    "经期": "menstruating",
}


@dataclass(frozen=True)
class RedFlag:
    """命中的红旗规则。``interrupt=True`` 时必须中断辨证、转急诊/就医提示。"""

    rule_id: str
    text: str
    action: str
    interrupt: bool = True
    hits: tuple[str, ...] = ()


# ---- 方剂与药材 ----


def _composition(formula: Any) -> list[str]:
    """从对象或映射中取组成药列表，兼容数据类与 dict。"""
    comp = getattr(formula, "composition", None)
    if comp is None and isinstance(formula, Mapping):
        comp = formula.get("composition")
    return list(comp or [])


def _canon_set(repo: KnowledgeRepository, names: list[str]) -> set[str]:
    out: set[str] = set()
    for n in names:
        out.add(repo.resolve_herb(n) or n)
    return out


def _composition_canon(repo: KnowledgeRepository, formula: Any) -> dict[str, str]:
    """组成药 -> 规范名。保留原文以便在提示中显示用户看到的写法。"""
    return {h: (repo.resolve_herb(h) or h) for h in _composition(formula)}


def _herb_records(repo: KnowledgeRepository) -> dict[str, dict]:
    """名称/别名 -> 药材记录；``name_resolution`` 作兜底。"""
    idx: dict[str, dict] = {}
    doc = repo.herbs()
    for h in doc.get("herbs") or []:
        idx.setdefault(h["name"], h)
        for alias in h.get("aliases") or []:
            idx.setdefault(alias, h)
    for alias, canon in (doc.get("name_resolution") or {}).items():
        rec = idx.get(canon)
        if rec is not None:
            idx.setdefault(alias, rec)
    return idx


def _herb_record(
    repo: KnowledgeRepository, name: str, records: dict[str, dict]
) -> dict | None:
    rec = records.get(name)
    if rec is not None:
        return rec
    canon = repo.resolve_herb(name)
    return records.get(canon) if canon else None


def _herbs_in(repo: KnowledgeRepository, formula: Any, names: list[str]) -> list[str]:
    """返回方中命中的禁忌药（用方剂里的原始写法）。"""
    targets = _canon_set(repo, names)
    return [h for h in _composition(formula) if (repo.resolve_herb(h) or h) in targets]


# ---- 配伍禁忌 ----


def _check_pairs(
    repo: KnowledgeRepository,
    formula: Any,
    comp: dict[str, str],
    section: str,
    category: str,
    level: str,
) -> list[tuple[str, str]]:
    data = repo.meta("safety").get(section) or {}
    pairs = list(data.get("pairs", [])) + list(data.get("extended_pairs", []))
    present: dict[str, str] = {}
    for raw, canon in comp.items():
        present.setdefault(canon, raw)

    findings: list[tuple[str, str]] = []
    for pair in pairs:
        side_a = _canon_set(repo, pair["a"]) & set(present)
        side_b = _canon_set(repo, pair["b"]) & set(present)
        if side_a and side_b:
            a_raw = present[sorted(side_a)[0]]
            b_raw = present[sorted(side_b)[0]]
            reason = pair.get("note") or (
                f"{a_raw} 与 {b_raw} 属{category}，禁止同方使用"
            )
            findings.append((
                level,
                f"{pair['id']} {category}：{a_raw}+{b_raw}。{reason}",
            ))
    return findings


# ---- 人口学禁忌 ----


def _demographic(profile: PatientProfile, attr: str) -> bool:
    """人口学状态：布尔字段优先，没有对应列时退回患者档案文本。

    患者表只有 ``past_history`` / ``allergy`` 两个自由文本列，没有「是否妊娠」
    这种字段，所以妊娠/哺乳/经期只能从医生填的档案里认。**只读档案，不读对话**
    ——文本到事实的判断归 Agent。
    """
    if getattr(profile, attr):
        return True
    text = " ".join(profile.conditions)
    return any(kw in text for kw, target in _DEMO_KEYS.items() if target == attr)


def _check_profile(
    repo: KnowledgeRepository, formula: Any, profile: PatientProfile
) -> list[tuple[str, str]]:
    """妊娠检查。妊娠有独立的禁用/慎用清单。"""
    findings: list[tuple[str, str]] = []
    if not _demographic(profile, "pregnant"):
        return findings

    preg = repo.meta("safety")["pregnancy"]
    forbidden = preg.get("forbidden") or {}
    caution = preg.get("caution") or {}

    hit = _herbs_in(repo, formula, forbidden.get("herbs") or [])
    if hit:
        findings.append((
            "block",
            f"PREG-FORBID 妊娠禁忌：妊娠禁用：{'、'.join(hit)}",
        ))
    hit2 = _herbs_in(repo, formula, caution.get("herbs") or [])
    if hit2:
        findings.append((
            "downgrade",
            f"PREG-CAUTION 妊娠慎用：妊娠慎用：{'、'.join(hit2)}，需医师权衡",
        ))
    return findings


# ---- 毒性 ----


def _check_toxicity(
    repo: KnowledgeRepository, formula: Any, records: dict[str, dict]
) -> list[tuple[str, str]]:
    """毒性处理口径。

    有毒/小毒不构成「不可用」：指南强推荐的方剂本身可能含此类药。正确做法是
    标注炮制与煎法要求，并约束剂量输出。只有大毒（level 3）才拦截。
    """
    findings: list[tuple[str, str]] = []
    policy = repo.meta("safety").get("toxicity_policy") or {}
    special = policy.get("special_processing") or {}

    for herb in _composition(formula):
        rec = _herb_record(repo, herb, records)
        if not rec or not rec.get("is_toxic"):
            continue
        level = int(rec.get("toxicity_level", 0))
        canon = rec["name"]
        labels = "、".join(rec.get("toxicity_labels") or []) or "未标注"
        base = f"{herb}（{canon}）毒性等级 {level}（{labels}）"
        reason = (
            f"{base}。{special[canon]}"
            if canon in special
            else f"{base}，需按规范炮制并按医嘱使用"
        )

        if level >= 3:
            findings.append((
                "block",
                f"TOX-L3 大毒药材：{reason}｜属大毒，一律不出方",
            ))
        else:
            findings.append(("warn", f"TOX-L{level} 毒性药材：{reason}"))
    return findings


# ---- 症状 / 证型禁忌 ----


_KNOWN_TRIGGERS = frozenset({"symptom", "syndrome", "profile"})


def _triggered(
    rule: dict,
    profile: PatientProfile,
    active_atoms: set[str],
    syndrome_id: str,
) -> bool:
    """禁忌触发：只吃「已录入原子 + 证型 id + 患者档案」。

    不看患者对话原文——文本到原子的判断归 Agent，这里只做集合与字段判断。
    """
    ttype = rule["trigger_type"]

    if ttype == "symptom":
        return bool(set(rule.get("l1_ids") or []) & active_atoms)

    if ttype == "syndrome":
        return bool(syndrome_id and syndrome_id in (rule.get("syndrome_ids") or []))

    if ttype == "profile":
        keywords = " ".join(rule.get("normalized") or [])
        if any(k in " ".join(profile.conditions) for k in rule.get("normalized") or []):
            return True
        # 妊娠/哺乳/经期没有独立的档案列，靠 normalized 关键词与布尔位对应
        return any(
            getattr(profile, attr)
            for kw, attr in _DEMO_KEYS.items()
            if kw in keywords
        )

    return False


def _check_symptom_taboo(
    repo: KnowledgeRepository,
    formula: Any,
    profile: PatientProfile,
    active_atoms: set[str],
    syndrome_id: str,
) -> list[tuple[str, str]]:
    # TB-11（妊娠）由 pregnancy 的独立禁用/慎用清单取代，跳过以免重复报告
    superseded = {"TB-11"}
    findings: list[tuple[str, str]] = []
    rules = (repo.meta("safety").get("symptom_taboo") or {}).get("rules") or []
    for rule in rules:
        if rule["id"] in superseded:
            continue
        ttype = rule["trigger_type"]
        if ttype not in _KNOWN_TRIGGERS:
            # 静默不触发最难排查：发布包与代码不同步时，这条是唯一线索
            findings.append((
                "warn", f"{rule['id']} 的 trigger_type={ttype} 未识别，已跳过"
            ))
            continue
        if not _triggered(rule, profile, active_atoms, syndrome_id):
            continue
        hit = _herbs_in(repo, formula, rule["herbs"])
        if not hit:
            continue
        findings.append((
            "downgrade",
            f"{rule['id']} 禁忌（{rule['trigger_type']}）："
            f"{'/'.join(rule['normalized'])}情况下不宜使用：{'、'.join(hit)}。"
            f"{rule.get('rationale', '')}",
        ))
    return findings


# ---- 红旗 ----


def _hit_outside_except(text: str, key: str, excepts: list[str]) -> bool:
    """关键词命中，且该次出现不落在任何排除短语内。

    红旗是纯子串匹配，`发热` 会命中「手心发热」「五心烦热」——那是阴虚内热的
    典型表述，不是感染性发热，误判会直接把患者踢出辨证流程。排除短语写在 KB
    的 `except` 字段里，保持"知识归知识、代码归代码"。
    """
    start = 0
    while True:
        i = text.find(key, start)
        if i < 0:
            return False
        start = i + 1
        covered = False
        for e in excepts:
            j = text.find(e)
            while j >= 0:
                if j <= i and i + len(key) <= j + len(e):
                    covered = True
                    break
                j = text.find(e, j + 1)
            if covered:
                break
        if not covered:
            return True


def check_red_flags(
    raw_text: str,
    repo: KnowledgeRepository,
    profile: PatientProfile | None = None,
) -> list[RedFlag]:
    """返回命中的红旗规则。任一 ``interrupt=True`` 即必须中断辨证。

    中断优先级高于一切：命中即不再进入证型推断与选方。
    """
    profile = profile or PatientProfile()
    out: list[RedFlag] = []

    for rf in repo.meta("syndromes").get("red_flags", []):
        excepts = rf.get("except") or []
        hit = [
            k for k in rf.get("keywords") or []
            if _hit_outside_except(raw_text, k, excepts)
        ]
        if hit:
            out.append(RedFlag(
                rule_id=rf["id"],
                text=rf["text"],
                action=rf["action"],
                interrupt=rf.get("interrupt", True),
                hits=tuple(hit),
            ))
        elif rf["id"] == "RF-06" and profile.age and profile.age > 40:
            out.append(RedFlag(
                rule_id=rf["id"],
                text=rf["text"],
                action=rf["action"],
                interrupt=rf.get("interrupt", True),
            ))
    return out


# ---- 方剂总检 ----


def check_formula(
    formula: Any,
    repo: KnowledgeRepository,
    profile: PatientProfile | None = None,
    active_atoms: set[str] | None = None,
    syndrome_id: str = "",
) -> SafetyReport:
    """四道检查合并结论：任一 block 即不出方，downgrade 则切备选方。"""
    profile = profile or PatientProfile()
    active_atoms = set(active_atoms or ())
    comp = _composition_canon(repo, formula)
    records = _herb_records(repo)

    findings: list[tuple[str, str]] = []
    findings += _check_pairs(
        repo, formula, comp, "incompatibility_18", "十八反", "block"
    )
    findings += _check_pairs(
        repo, formula, comp, "antagonism_19", "十九畏", "block"
    )
    findings += _check_profile(repo, formula, profile)
    findings += _check_toxicity(repo, formula, records)
    findings += _check_symptom_taboo(
        repo, formula, profile, active_atoms, syndrome_id
    )

    if any(level == "block" for level, _ in findings):
        action = "block"
    elif any(level == "downgrade" for level, _ in findings):
        action = "downgrade"
    else:
        action = "ok"

    return SafetyReport(
        action=action,
        reasons=[text for _, text in findings],
        blocks=[text for level, text in findings if level == "block"],
    )
