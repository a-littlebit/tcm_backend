"""证据阶段的取证方向建议：纯集合运算，不判证型、不分主次。

口径见 docs/superpowers/specs/2026-11-30-add-symptoms-suggestions-design.md §3。
只取判据的 ``alternatives``（含 group 展开），不碰 ``modifiers``；不修改状态、
不做模糊匹配、不生成新症状名。
"""

from __future__ import annotations

from tcm_inference.domain.state import InferenceState


def _expand(ref: dict, groups: dict[str, list[str]]) -> list[str]:
    if "atom" in ref:
        return [ref["atom"]]
    return list(groups.get(ref["group"], ()))


def _criterion_atoms(item: dict, groups: dict[str, list[str]]) -> list[str]:
    out: list[str] = []
    for ref in item.get("alternatives") or []:
        out.extend(_expand(ref, groups))
    return out


def suggest_next_atoms(
    state: InferenceState, repo, added: list[str]
) -> list[str]:
    """按当前证据给出最多 2 个可继续追问的原子名；无候选返回空列表。"""
    if not added:
        return []
    groups = repo.atom_groups
    active = state.active_ids()
    denied = {
        aid for aid, ev in state.evidence.items()
        if ev.status == "denied_by_agent"
    }
    new = set(added)

    def score(syn: dict):
        a_p = s_p = d_p = d_s = 0
        for item in syn.get("primary") or []:
            atoms = set(_criterion_atoms(item, groups))
            if atoms & active:
                a_p += 1
            if atoms & denied:
                d_p += 1
        for item in syn.get("secondary") or []:
            atoms = set(_criterion_atoms(item, groups))
            if atoms & active:
                s_p += 1
            if atoms & denied:
                d_s += 1
        return (-a_p, -s_p, d_p, d_s, syn["id"])

    pool = []
    for syn in repo.syndromes():
        for item in (syn.get("primary") or []) + (syn.get("secondary") or []):
            if set(_criterion_atoms(item, groups)) & new:
                pool.append(syn)
                break
    if not pool:
        return []

    top = min(pool, key=score)
    chosen: dict[str, str] = {}
    for kind in ("primary", "secondary"):
        for item in sorted(top.get(kind) or [], key=lambda x: x.get("no", 0)):
            candidate = next(
                (
                    aid for aid in _criterion_atoms(item, groups)
                    if aid not in active and aid not in denied
                ),
                None,
            )
            if candidate is not None:
                chosen[kind] = candidate
                break  # 每档只取一条
    picked = [chosen[k] for k in ("primary", "secondary") if k in chosen]
    picked = list(dict.fromkeys(picked))[:2]
    atoms = repo.atoms()
    return [atoms[aid]["name"] for aid in picked if aid in atoms]
