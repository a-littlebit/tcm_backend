"""label → 显示样式；去重与裁剪已在子图查询里做过。"""

GROUP_COLORS = {
    "TCM_Syndrome": "#8BC34A",
    "TCM_Atom": "#5C9BD1",
    "TCM_Formula": "#D9A05B",
    "TCM_Herb": "#9C7BD1",
    "TCM_Source": "#8D8D8D",
    "TCM_GuideFormula": "#D96B6B",
}

DEFAULT_COLOR = "#B0B0B0"

TITLE_FIELDS = (
    "name",
    "syndrome_id",
    "atom_id",
    "formula_id",
    "function",
    "composition",
    "source",
    "treatment_principle",
)


def decorate(nodes: list[dict], edges: list[dict]) -> dict:
    decorated = []
    for node in nodes:
        color = GROUP_COLORS.get(node.get("group", ""), DEFAULT_COLOR)
        decorated.append({
            **node,
            "title": _title(node),
            "color": {"background": color, "border": color},
            "font": {"color": "#2C2C2A"},
        })
    return {"nodes": decorated, "edges": edges}


def _title(node: dict) -> str:
    props = node.get("title") or {}
    lines = [
        f"{key}: {props[key]}" for key in TITLE_FIELDS
        if props.get(key) and len(str(props[key])) <= 80
    ]
    return node["label"] + ("\n" + "\n".join(lines[:6]) if lines else "")
