"""证型推断（档位辨证）。

逐字保留原型 ``agent/diagnose.py`` 的判据与打分规则：

- 归一口径：主症按 2 项、次症按 5 项归一后截顶 1.0；
- 档位：confirmed（主症≥min_primary 且 次症≥min_secondary）/
  suspected（(m+s)≥2 且至少一项达门槛）/ excluded；
- 判据项 ``alternatives`` 之间取或，组内原子取或；``match == "any"`` 时
  命中其一即满足（如「舌淡或红」）；无 ``alternatives`` 的项不计分；
- 按原子去重后计数，避免同一临床事实被算成两项；
- ``_effective_cap``：自述/点选按 1.0，多模态按 ``recognition_cap``。

本模块为纯函数：输入 :class:`SymptomHit` 列表，输出 :class:`DiagnosisSnapshot`，
不做 I/O；知识全部来自 :class:`KnowledgeRepository`。
"""

from __future__ import annotations

from ..domain.result import Candidate, CompositeHint, DiagnosisSnapshot, EvidenceItem
from ..domain.state import InferenceState, Stage
from ..graph.repository import KnowledgeRepository
from ..text.types import SymptomHit
from .base import Deps, StepNotReady, symptom_hits

# 档内排序权重
W_PRIMARY = 0.40
W_SECONDARY = 0.35
W_TONGUE_PULSE = 0.25
# 舌与脉同时来自多模态时的排序加成（不对外称置信度）
MULTIMODAL_BONUS = 0.10
# 复合证判定阈值
COMPOSITE_GAP = 0.10

# 多模态客观证据来源。兼容原型的 ``tongue`` / ``pulse`` 与新契约的
# ``tongue_model`` / ``pulse_device``。
OBJECTIVE_SOURCES = ("tongue", "pulse", "tongue_model", "pulse_device")
# 患者主动提供的证据来源：限制不在模型识别能力，不打 recognition_cap。
SELF_REPORTED_SOURCES = ("text", "click")

PRIMARY_REF = 2.0
SECONDARY_REF = 5.0


def _hits_by_atom(hits: list[SymptomHit]) -> dict[str, list[SymptomHit]]:
    out: dict[str, list[SymptomHit]] = {}
    for h in hits:
        out.setdefault(h.atom_id, []).append(h)
    return out


def _is_objective(h: SymptomHit) -> bool:
    return h.source in OBJECTIVE_SOURCES


def _effective_cap(
    repo: KnowledgeRepository,
    atom_id: str,
    by_atom: dict[str, list[SymptomHit]],
) -> float:
    """证据来源决定 cap：自述/点选按 1.0，多模态按模型能力。

    若该项是患者自己说出来或点选的，限制不在模型识别能力，而在信息是否存在，
    因此不能用模型的 recognition_cap 打折。
    """
    seen = by_atom.get(atom_id)
    if seen and any(h.source in SELF_REPORTED_SOURCES for h in seen):
        return 1.0
    return float(repo.atom(atom_id).get("recognition_cap", 1.0))


def _ref_atoms(ref: dict, groups: dict[str, dict], strict_groups: bool = False) -> list[str]:
    if "atom" in ref:
        return [ref["atom"]]
    atoms = list(groups[ref["group"]]["atoms"])
    return atoms[:1] if strict_groups else atoms


def _eval_item(
    repo: KnowledgeRepository,
    item: dict,
    by_atom: dict[str, list[SymptomHit]],
    groups: dict[str, dict],
    kind: str,
    strict_groups: bool = False,
) -> EvidenceItem:
    """一项判据是否满足：alternatives 之间取或，组内原子取或。"""
    matched: list[str] = []
    satisfied_by: list[str] = []
    for ref in item.get("alternatives", []):
        atoms = _ref_atoms(ref, groups, strict_groups)
        present = [a for a in atoms if a in by_atom]
        matched.extend(atoms)
        if present:
            satisfied_by.extend(present)
    return EvidenceItem(
        kind=kind,  # type: ignore[arg-type]
        text=item.get("text", ""),
        satisfied=bool(satisfied_by),
        matched_atoms=sorted(set(matched)),
        satisfied_by=sorted(set(satisfied_by)),
        missing=[repo.atom(a)["name"] for a in sorted(set(matched) - set(satisfied_by))],
    )


def _eval_tongue_pulse(
    repo: KnowledgeRepository,
    specs: list[tuple[str, dict]],
    by_atom: dict[str, list[SymptomHit]],
) -> tuple[list[EvidenceItem], float]:
    """舌色 / 苔 / 舌形 / 脉。返回 (证据项, t_ratio)。

    项级 cap = 该项原子有效 cap 的最小值；t_ratio 是各项的加权平均，
    因此项数不同不影响可比性。

    两类特殊项：
    - atoms 为空（如原文只规定舌质未规定舌苔）：跳过，不参与打分
    - optional=True（如「或有齿痕」「或有裂纹」）：只在患者确实具备时才计入，
      缺失不扣分——指南用的是「或」，不是必要条件
    """
    entries: list[EvidenceItem] = []
    caps: list[float] = []
    hits_flag: list[int] = []

    for kind, spec in specs:
        atoms = spec.get("atoms") or []
        if not atoms:
            continue

        present = [a for a in atoms if a in by_atom]
        match = str(spec.get("match") or "all").lower()
        satisfied = bool(present) if match == "any" else len(present) == len(atoms)

        if spec.get("optional") and not present:
            # 可选特征缺失不计分也不扣分，仅在医生端留一行说明
            entries.append(EvidenceItem(
                kind=kind,  # type: ignore[arg-type]
                text=spec.get("text", ""),
                satisfied=False,
                matched_atoms=list(atoms),
                satisfied_by=[],
                missing=[],
            ))
            continue

        caps.append(min(_effective_cap(repo, a, by_atom) for a in atoms))
        hits_flag.append(1 if satisfied else 0)
        entries.append(EvidenceItem(
            kind=kind,  # type: ignore[arg-type]
            text=spec.get("text", ""),
            satisfied=satisfied,
            matched_atoms=list(atoms),
            satisfied_by=present,
            missing=[repo.atom(a)["name"] for a in atoms if a not in present],
        ))

    total = sum(caps)
    ratio = (sum(h * c for h, c in zip(hits_flag, caps)) / total) if total else 0.0
    return entries, ratio


def diagnose(
    hits: list[SymptomHit],
    repo: KnowledgeRepository,
    profile: object | None = None,
) -> DiagnosisSnapshot:
    """返回按档位与得分排序的证型候选快照（含 excluded）。

    ``profile`` 预留给后续步骤（人口学修正），当前判据不依赖它。
    """
    del profile  # 当前原型判据不使用人口学信息
    by_atom = _hits_by_atom(hits)
    groups = repo.meta("syndromes").get("groups") or {}
    rows: list[tuple[Candidate, bool]] = []

    for syn in repo.syndromes():
        evidence: list[EvidenceItem] = []

        # 没有 alternatives 的判据项永远无法满足，必须排除在计分之外：
        # 否则它既把证型永久卡在 suspected（如 S-09 的「胃痛日久不愈」），
        # 又会在追问里被当成"永远缺的一项"反复问。
        unjudgeable: list[str] = []

        primary_items: list[EvidenceItem] = []
        for item in syn["primary"]:
            ev = _eval_item(repo, item, by_atom, groups, "primary")
            evidence.append(ev)
            if not item.get("alternatives"):
                unjudgeable.append(item.get("text", ""))
                continue
            primary_items.append(ev)

        secondary_items: list[EvidenceItem] = []
        for item in syn["secondary"]:
            ev = _eval_item(repo, item, by_atom, groups, "secondary")
            evidence.append(ev)
            if not item.get("alternatives"):
                unjudgeable.append(item.get("text", ""))
                continue
            secondary_items.append(ev)

        tongue = syn["tongue"]
        tp_entries, t_ratio = _eval_tongue_pulse(
            repo,
            [
                ("tongue", tongue["color"]),
                ("tongue", tongue["coating"]),
                ("tongue", tongue.get("shape") or {}),
                ("pulse", syn["pulse"]),
            ],
            by_atom,
        )
        evidence.extend(tp_entries)

        # 按原子去重后计数：判据并集会产生措辞不同但指向同一原子的条目，
        # 不去重会把同一临床事实算成两项，虚增命中数、抬高档位。
        used_atoms: set[str] = set()

        def count_hits(items: list[EvidenceItem]) -> int:
            n = 0
            for e in items:
                if not e.satisfied:
                    continue
                fresh = set(e.satisfied_by) - used_atoms
                if not fresh:
                    continue
                used_atoms.update(fresh)
                n += 1
            return n

        m = count_hits(primary_items)
        s = count_hits(secondary_items)

        # 判据门槛默认「主症≥2 且 次症≥2」；极少数证型原文只列 1 项主症，
        # 可在证型上用 gate 覆盖，并必须在 note 里说明这是结构适配而非放宽判据。
        gate = syn.get("gate") or {}
        min_p = gate.get("min_primary", 2)
        min_s = gate.get("min_secondary", 2)

        # 疑似还需要「至少两项证据」：单凭一个「胃脘痞满」就成候选会挤占 top3。
        if m >= min_p and s >= min_s:
            tier = "confirmed"
        elif (m + s) >= 2 and (m >= min_p or s >= min_s):
            tier = "suspected"
        else:
            tier = "excluded"

        # 靠放宽主症门槛进的档，排序时让位于达标门槛正常的候选。
        gate_relaxed = bool(gate) and m < 2

        p_ratio = min(m / PRIMARY_REF, 1.0)
        s_ratio = min(s / SECONDARY_REF, 1.0)
        score = (
            W_PRIMARY * p_ratio
            + W_SECONDARY * s_ratio
            + W_TONGUE_PULSE * t_ratio
        )

        # 多模态加成：舌色与脉象同时来自多模态
        color_atoms = set(tongue["color"].get("atoms") or [])
        pulse_atoms = set(syn["pulse"].get("atoms") or [])
        has_tongue_model = any(
            a in color_atoms for a in by_atom
            if any(_is_objective(h) for h in by_atom[a])
        )
        has_pulse_model = any(
            a in pulse_atoms for a in by_atom
            if any(_is_objective(h) for h in by_atom[a])
        )
        if has_tongue_model and has_pulse_model:
            score += MULTIMODAL_BONUS

        missing_for_confirm: list[str] = []
        # excluded 也给追问建议：否则用户只知道"判不出来"，不知道该补什么。
        if tier != "confirmed":
            miss_p = [e.text for e in primary_items if not e.satisfied]
            miss_s = [e.text for e in secondary_items if not e.satisfied]
            if m < min_p:
                need = min_p - m
                missing_for_confirm.append(
                    f"主症缺 {need} 项：{'、'.join(miss_p[:need]) or '（无可用项）'}"
                )
            if s < min_s:
                need = min_s - s
                missing_for_confirm.append(
                    f"次症缺 {need} 项：{'、'.join(miss_s[:need]) or '（无可用项）'}"
                )

        rows.append((
            Candidate(
                syndrome_id=syn["id"],
                name=syn["name"],
                tier=tier,  # type: ignore[arg-type]
                score=round(score, 4),
                m=m,
                s=s,
                t_ratio=round(t_ratio, 4),
                evidence=evidence,
                missing_for_confirm=missing_for_confirm,
            ),
            gate_relaxed,
        ))

    # 先按档位（confirmed > suspected > excluded）；档内「门槛正常的」优先于
    # 「靠放宽门槛进来的」，再按得分降序。
    tier_rank = {"confirmed": 0, "suspected": 1, "excluded": 2}
    rows.sort(key=lambda r: (tier_rank[r[0].tier], r[1], -r[0].score))
    candidates = [c for c, _ in rows]

    snapshot = DiagnosisSnapshot(candidates=candidates)
    snapshot.composite = detect_composite(snapshot)
    return snapshot


def _missing_unique_to(a: Candidate, b: Candidate) -> list[str]:
    """只在 a 的判据里出现、且尚未满足、且有对应原子的项。

    问这些才有鉴别力：答"是"只会抬高 a 的分数，不会同时抬高 b。
    """
    keys_b = {(e.text or "").strip() for e in b.evidence}
    out: list[str] = []
    for e in a.evidence:
        text = (e.text or "").strip()
        if e.satisfied or not text or not e.matched_atoms:
            continue
        if e.kind not in ("primary", "secondary"):
            continue
        if text in keys_b:
            continue
        out.append(text)
    return out


def detect_composite(snapshot: DiagnosisSnapshot) -> CompositeHint | None:
    """找出同时成立、得分接近且判据互斥的证型对。

    判据互斥 = 至少存在一方独有、尚未满足的判据项：两者判据完全重叠时，
    靠任何打分都分不出来，追问也无从下手，不构成可鉴别的兼证。
    """
    confirmed = [c for c in snapshot.candidates if c.tier == "confirmed"]
    for i in range(len(confirmed)):
        for j in range(i + 1, len(confirmed)):
            a, b = confirmed[i], confirmed[j]
            gap = abs(a.score - b.score)
            if gap >= COMPOSITE_GAP:
                continue
            # 先问「挑战者」b 独有的项：答"是"才会把 b 抬过 a、翻转结论。
            disc = _missing_unique_to(b, a) + _missing_unique_to(a, b)
            if not disc:
                continue
            return CompositeHint(
                primary_id=a.syndrome_id,
                primary_name=a.name,
                secondary_id=b.syndrome_id,
                secondary_name=b.name,
                gap=round(gap, 4),
                tie=gap <= 1e-9,
                discriminators=disc[:4],
            )
    return None


# ---- 步骤包装：状态 -> 状态 ----

STEP_NAME = "diagnose"


def precheck(state: InferenceState, deps: Deps | None = None) -> None:
    # 只算当前有效的知识库原子：被删的证据与库外伪原子都不能支撑辨证。
    usable = state.active_ids()
    if deps is not None:
        known = deps.repo.atoms()
        usable = {aid for aid in usable if aid in known}
    if not usable:
        raise StepNotReady("no_evidence", "先 ingest/normalize 得到原子证据")


def run(state: InferenceState, deps: Deps) -> InferenceState:
    """对当前全部证据重算候选，清空所有下游结论。

    ``top is None`` 不视为错误：仍有 ``m+s>=1`` 的线索时可以进入 followup
    继续问，只有出方步骤才要求 ``top`` 存在。
    """
    precheck(state, deps)
    snapshot = diagnose(symptom_hits(state, deps.repo), deps.repo)
    return state.model_copy(update={
        "diagnosis": snapshot,
        "stage": Stage.DIAGNOSED,
        "followup": None,
        "formulas": None,
        "ancient": None,
    })
