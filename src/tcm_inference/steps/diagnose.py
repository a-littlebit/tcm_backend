"""证型推断（档位辨证）。

逐字保留原型 ``agent/diagnose.py`` 的判据与档位规则：

- 档位：confirmed（主症≥min_primary 且 次症≥min_secondary）/
  suspected（(m+s)≥2 且至少一项达门槛）/ excluded；
- ``need``：还差几项判据才能 confirmed，排序按它升序；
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

# 门槛默认值：证型可用 gate 覆盖。
DEFAULT_MIN_PRIMARY = 2
DEFAULT_MIN_SECONDARY = 2

# 多模态客观证据来源。兼容原型的 ``tongue`` / ``pulse`` 与新契约的
# ``tongue_model`` / ``pulse_device``。
OBJECTIVE_SOURCES = ("tongue", "pulse", "tongue_model", "pulse_device")
# 患者主动提供的证据来源：限制不在模型识别能力，不打 recognition_cap。
SELF_REPORTED_SOURCES = ("text", "click")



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


def _ref_atoms(
    ref: dict, groups: dict[str, list[str]], strict_groups: bool = False
) -> list[str]:
    if "atom" in ref:
        return [ref["atom"]]
    atoms = list(groups[ref["group"]])
    return atoms[:1] if strict_groups else atoms


def _eval_item(
    repo: KnowledgeRepository,
    item: dict,
    by_atom: dict[str, list[SymptomHit]],
    groups: dict[str, list[str]],
    kind: str,
    strict_groups: bool = False,
    unavailable: set[str] | None = None,
) -> EvidenceItem:
    """一项判据是否满足：alternatives 之间取或，组内原子取或。

    ``unavailable`` 是已否认/已撤回的原子：它们只能留痕，不能再作为可补项。
    """
    unavailable = unavailable or set()
    matched: list[str] = []
    satisfied_by: list[str] = []
    for ref in item.get("alternatives", []):
        atoms = _ref_atoms(ref, groups, strict_groups)
        present = [a for a in atoms if a in by_atom]
        matched.extend(atoms)
        if present:
            satisfied_by.extend(present)
    matched_set = set(matched)
    available = matched_set - unavailable
    return EvidenceItem(
        kind=kind,  # type: ignore[arg-type]
        text=item.get("text", ""),
        satisfied=bool(satisfied_by),
        matched_atoms=sorted(matched_set),
        satisfied_by=sorted(set(satisfied_by)),
        missing=[
            repo.atom(a)["name"]
            for a in sorted(available - set(satisfied_by))
        ],
        blocked=bool(matched_set) and not available,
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
    unavailable: set[str] | None = None,
) -> DiagnosisSnapshot:
    """返回按 need 升序的证型候选快照（含 excluded）。

    ``profile`` 预留给后续步骤（人口学修正），当前判据不依赖它。
    ``unavailable`` 是已否认/已撤回的原子，不能作为可补项。
    """
    del profile  # 当前原型判据不使用人口学信息
    unavailable = unavailable or set()
    # 已否认/已撤回的原子即使出现在 hits 里也不算证据。
    by_atom = _hits_by_atom([h for h in hits if h.atom_id not in unavailable])
    groups = repo.atom_groups
    rows: list[Candidate] = []

    for syn in repo.syndromes():
        evidence: list[EvidenceItem] = []

        # 没有 alternatives 的判据项永远无法满足，必须排除在计分之外：
        # 否则它既把证型永久卡在 suspected（如 S-09 的「胃痛日久不愈」），
        # 又会在追问里被当成"永远缺的一项"反复问。
        unjudgeable: list[str] = []

        primary_items: list[EvidenceItem] = []
        for item in syn["primary"]:
            ev = _eval_item(repo, item, by_atom, groups, "primary", unavailable=unavailable)
            evidence.append(ev)
            if not item.get("alternatives"):
                unjudgeable.append(item.get("text", ""))
                continue
            primary_items.append(ev)

        secondary_items: list[EvidenceItem] = []
        for item in syn["secondary"]:
            ev = _eval_item(repo, item, by_atom, groups, "secondary", unavailable=unavailable)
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
        min_p = gate.get("min_primary", DEFAULT_MIN_PRIMARY)
        min_s = gate.get("min_secondary", DEFAULT_MIN_SECONDARY)

        # 疑似还需要「至少两项证据」：单凭一个「胃脘痞满」就成候选会挤占 top3。
        if m >= min_p and s >= min_s:
            tier = "confirmed"
        elif (m + s) >= 2 and (m >= min_p or s >= min_s):
            tier = "suspected"
        else:
            tier = "excluded"

        # need = 还差几项判据才能 confirmed。两类不可达：
        # 1) 有原子映射的判据项本身就少于门槛（如 S-09）；
        # 2) 剩余可补项少于门槛——被否认/撤回的原子不再算可补。
        usable_p = [e for e in primary_items if not e.blocked]
        usable_s = [e for e in secondary_items if not e.blocked]
        reachable = len(usable_p) >= min_p and len(usable_s) >= min_s
        need = (
            max(0, min_p - m) + max(0, min_s - s) if reachable else None
        )

        blocked_for_confirm = [
            e.text for e in primary_items + secondary_items if e.blocked
        ]

        missing_for_confirm: list[str] = []
        # excluded 也给追问建议：否则用户只知道"判不出来"，不知道该补什么。
        if tier != "confirmed" and reachable:
            miss_p = [e.text for e in usable_p if not e.satisfied]
            miss_s = [e.text for e in usable_s if not e.satisfied]
            lack_p = max(0, min_p - m)
            lack_s = max(0, min_s - s)
            if lack_p:
                missing_for_confirm.append(
                    f"主症缺 {lack_p} 项：{'、'.join(miss_p[:lack_p]) or '（无可用项）'}"
                )
            if lack_s:
                missing_for_confirm.append(
                    f"次症缺 {lack_s} 项：{'、'.join(miss_s[:lack_s]) or '（无可用项）'}"
                )

        rows.append(Candidate(
            syndrome_id=syn["id"],
            name=syn["name"],
            tier=tier,  # type: ignore[arg-type]
            m=m,
            s=s,
            t_ratio=round(t_ratio, 4),
            need=need,
            blocked_for_confirm=blocked_for_confirm,
            min_primary=min_p,
            min_secondary=min_s,
            evidence=evidence,
            missing_for_confirm=missing_for_confirm,
        ))

    # need 是主键：0 项缺口即 confirmed，跨档逆序在定义上不存在。
    # tier 只用于同 need 时把 excluded 压在 suspected 之后；再按 id 稳定排序。
    tier_rank = {"confirmed": 0, "suspected": 1, "excluded": 2}
    rows.sort(key=lambda c: (
        (1, 0) if c.need is None else (0, c.need),
        tier_rank[c.tier],
        c.syndrome_id,
    ))

    snapshot = DiagnosisSnapshot(candidates=rows)
    snapshot.composite = detect_composite(snapshot)
    return snapshot


def _missing_unique_to(a: Candidate, b: Candidate) -> list[str]:
    """只在 a 的判据里出现、且尚未满足、且有对应原子的项。

    问这些才有鉴别力：答"是"只会抬高 a 的判据计数，不会同时抬高 b。
    """
    keys_b = {(e.text or "").strip() for e in b.evidence}
    out: list[str] = []
    for e in a.evidence:
        text = (e.text or "").strip()
        if e.satisfied or getattr(e, "blocked", False) or not text or not e.matched_atoms:
            continue
        if e.kind not in ("primary", "secondary"):
            continue
        if text in keys_b:
            continue
        out.append(text)
    return out


def detect_composite(snapshot: DiagnosisSnapshot) -> CompositeHint | None:
    """两个及以上证型同时成立时的提示，交医生人工鉴别。

    不再比较分数：``need == 0`` 的候选一律视为同时成立。``discriminators``
    只列「一方独有且尚未满足」的判据项，供面板展示；系统不会据此自动追问。
    """
    confirmed = [c for c in snapshot.candidates if c.tier == "confirmed"]
    if len(confirmed) < 2:
        return None

    discriminators: list[str] = []
    for i in range(len(confirmed)):
        for j in range(i + 1, len(confirmed)):
            a, b = confirmed[i], confirmed[j]
            for text in _missing_unique_to(a, b) + _missing_unique_to(b, a):
                if text not in discriminators:
                    discriminators.append(text)

    return CompositeHint(
        syndrome_ids=[c.syndrome_id for c in confirmed],
        names=[c.name for c in confirmed],
        discriminators=discriminators[:6],
    )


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
    unavailable = {
        aid for aid, ev in state.evidence.items() if ev.status != "active"
    }
    snapshot = diagnose(
        symptom_hits(state, deps.repo), deps.repo, unavailable=unavailable
    )
    return state.model_copy(update={
        "diagnosis": snapshot,
        "stage": Stage.DIAGNOSED,
        "followup": None,
        "formulas": None,
        "ancient": None,
    })
