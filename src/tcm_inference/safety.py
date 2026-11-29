"""安全校验。

四道检查按 ``safety_rules.check_order`` 执行：红旗 → 人口学 → 配伍禁忌 → 毒性 →
症状/证型禁忌。命中即产出原因；最终 ``action`` 决定是照常输出、切备选方，还是不出方。

本模块为纯函数，不做 I/O，不依赖 LLM；知识全部由图提供：``herb_records`` /
``incompatible_pairs`` / ``taboo_rules`` / ``red_flags`` 只出「数据形状」，分级、
文案、去重等判定语义留在 Python 里。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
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

# 配伍禁忌的稳定输出顺序：十八反在前，同类按 rule_id
_PAIR_KIND_ORDER = {"十八反": 0, "十九畏": 1}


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


def _canonical_names(raw_names: Iterable[str], recs: dict[str, dict]) -> list[str]:
    """方中药 -> 规范名，按方中首次出现的顺序去重。

    库外名字保留字面：拿不到记录不等于可以静默丢弃，否则「方里有禁忌药」
    会因为知识库没收录而看不出来。
    """
    out: list[str] = []
    for raw in raw_names:
        canon = (recs.get(raw) or {}).get("name") or raw
        if canon not in out:
            out.append(canon)
    return out


def _hit_names(
    raw_names: Iterable[str], recs: dict[str, dict], forbidden: Iterable[str]
) -> list[str]:
    """返回方中命中禁忌的药（用方剂里的原始写法，保持医生看到的字面）。"""
    targets = set(forbidden)
    out: list[str] = []
    for raw in raw_names:
        canon = (recs.get(raw) or {}).get("name") or raw
        if canon in targets and raw not in out:
            out.append(raw)
    return out


# ---- 配伍禁忌 ----


def _check_pairs(pairs: list[dict]) -> list[tuple[str, str]]:
    """十八反 / 十九畏。

    ``incompatible_pairs`` 给的是边：同一规则在方里有多个写法时会返回多行
    （如方中同时有「甘草」「炙甘草」+「甘遂」）。按 ``rule_id`` 去重，取
    ``sorted([a, b])`` 最小的那个组合，保证一条规则只报一次且结果稳定。
    """
    chosen: dict[str, tuple[tuple[str, str], dict]] = {}
    for pair in pairs:
        key = tuple(sorted((pair["a"], pair["b"])))
        current = chosen.get(pair["rule_id"])
        if current is None or key < current[0]:
            chosen[pair["rule_id"]] = (key, pair)

    rows: list[tuple[int, str, str]] = []
    for rule_id, (_, pair) in chosen.items():
        a, b = pair["a"], pair["b"]
        note = pair.get("note") or f"{a} 与 {b} 属{pair['kind']}，禁止同方使用"
        rows.append((
            _PAIR_KIND_ORDER.get(pair["kind"], len(_PAIR_KIND_ORDER)),
            rule_id,
            f"{rule_id} {pair['kind']}：{a}+{b}。{note}",
        ))
    rows.sort()
    return [("block", text) for _, _, text in rows]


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


def _check_pregnancy(
    profile: PatientProfile, raw_names: list[str], recs: dict[str, dict]
) -> list[tuple[str, str]]:
    """妊娠检查。妊娠有独立的禁用/慎用清单，分级记在药材节点上。"""
    if not _demographic(profile, "pregnant"):
        return []

    def flagged(level: str) -> list[str]:
        return [
            raw for raw in raw_names
            if (recs.get(raw) or {}).get("pregnancy") == level
        ]

    findings: list[tuple[str, str]] = []
    hit = flagged("forbidden")
    if hit:
        findings.append((
            "block",
            f"PREG-FORBID 妊娠禁忌：妊娠禁用：{'、'.join(hit)}",
        ))
    hit2 = flagged("caution")
    if hit2:
        findings.append((
            "downgrade",
            f"PREG-CAUTION 妊娠慎用：妊娠慎用：{'、'.join(hit2)}，需医师权衡",
        ))
    return findings


# ---- 毒性 ----


def _check_toxicity(
    raw_names: list[str], recs: dict[str, dict]
) -> list[tuple[str, str]]:
    """毒性处理口径。

    有毒/小毒不构成「不可用」：指南强推荐的方剂本身可能含此类药。正确做法是
    标注炮制与煎法要求，并约束剂量输出。只有大毒（level 3）才拦截。
    """
    findings: list[tuple[str, str]] = []
    for herb in raw_names:
        rec = recs.get(herb)
        if not rec or not rec.get("is_toxic"):
            continue
        level = int(rec.get("toxicity_level") or 0)
        labels = "、".join(rec.get("toxicity_labels") or []) or "未标注"
        base = f"{herb}（{rec['name']}）毒性等级 {level}（{labels}）"
        processing = rec.get("processing")
        reason = (
            f"{base}。{processing}"
            if processing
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


def _rule_triggered(
    rule: dict,
    profile: PatientProfile,
    active_atoms: set[str],
    syndrome_id: str,
) -> bool:
    """禁忌触发：只吃「已录入原子 + 证型 id + 患者档案」。

    不看患者对话原文——文本到原子的判断归 Agent，这里只做集合与字段判断。
    """
    ttype = rule["trigger_type"]
    triggers = rule.get("triggers") or []

    if ttype == "symptom":
        return any(
            t["kind"] == "atom" and t["id"] in active_atoms for t in triggers
        )

    if ttype == "syndrome":
        return bool(syndrome_id) and any(
            t["kind"] == "syndrome" and t["id"] == syndrome_id for t in triggers
        )

    if ttype == "profile":
        normalized = rule.get("normalized") or []
        if any(k in " ".join(profile.conditions) for k in normalized):
            return True
        # 妊娠/哺乳/经期没有独立的档案列，靠 normalized 关键词与布尔位对应
        keywords = " ".join(normalized)
        return any(
            getattr(profile, attr)
            for kw, attr in _DEMO_KEYS.items()
            if kw in keywords
        )

    return False


def _check_taboo_rules(
    rules: list[dict],
    raw_names: list[str],
    recs: dict[str, dict],
    profile: PatientProfile,
    active_atoms: set[str],
    syndrome_id: str,
) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    for rule in sorted(rules, key=lambda r: r["rule_id"]):
        # 妊娠由 pregnancy 的独立清单取代（图上的 superseded_by），跳过以免重复报告
        if rule.get("superseded_by"):
            continue
        ttype = rule["trigger_type"]
        if ttype not in _KNOWN_TRIGGERS:
            # 静默不触发最难排查：发布包与代码不同步时，这条是唯一线索
            findings.append((
                "warn",
                f"{rule['rule_id']} 的 trigger_type={ttype} 未识别，已跳过",
            ))
            continue
        if not _rule_triggered(rule, profile, active_atoms, syndrome_id):
            continue
        hit = _hit_names(raw_names, recs, rule.get("forbidden") or [])
        if not hit:
            continue
        findings.append((
            "downgrade",
            f"{rule['rule_id']} 禁忌（{ttype}）："
            f"{'/'.join(rule.get('normalized') or [])}情况下不宜使用："
            f"{'、'.join(hit)}。{rule.get('rationale', '')}",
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

    for rf in repo.red_flags():
        excepts = rf.get("except") or []
        hit = [
            k for k in rf.get("keywords") or []
            if _hit_outside_except(raw_text, k, excepts)
        ]
        if hit:
            out.append(RedFlag(
                rule_id=rf["rule_id"],
                text=rf["text"],
                action=rf["action"],
                interrupt=rf.get("interrupt", True),
                hits=tuple(hit),
            ))
        elif rf["rule_id"] == "RF-06" and profile.age and profile.age > 40:
            out.append(RedFlag(
                rule_id=rf["rule_id"],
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
    raw_names = list(dict.fromkeys(_composition(formula)))
    recs = repo.herb_records(raw_names)
    names = _canonical_names(raw_names, recs)

    findings: list[tuple[str, str]] = []
    findings += _check_pairs(repo.incompatible_pairs(names))
    findings += _check_pregnancy(profile, raw_names, recs)
    findings += _check_toxicity(raw_names, recs)
    findings += _check_taboo_rules(
        repo.taboo_rules(names), raw_names, recs, profile, active_atoms, syndrome_id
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
