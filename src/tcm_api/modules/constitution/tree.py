"""脾胃体质自检：跳题树 + 计分 + 分型。纯逻辑，不碰 I/O。

**一个端点、无状态**：客户端每答一题把累计 `answers` 整份发上来，后端从答案
推导当前走到哪一步。`path` 由后端推导，客户端无法构造不存在的路径。

计分与阈值照抄旧 `HealthAssesment.vue`：
- 核心终止题 0–2 分
- 伴随症状三组（JFE / CGN / BDH）各 1 分，**最多同时命中两组**
- 快速补充 sleep / mood 各 1 分
- 总分可达 **1–6**：≤2 正常、≤5 轻度、6 中度、>8 重度（**不可达，保留不删**）
- 分型顺序写死：J/F → 脾胃虚寒，C/G/N → 湿热蕴脾（不可达），B/D/I → 食滞胃脘

**别"优化"掉补充两题**：删了总分上限从 6 降到 4，中度整档失效。
"""

from __future__ import annotations

from typing import Any

ADVICE_KEYS = (
    "normal", "mild", "moderate_spleen_cold", "moderate_damp_heat",
    "moderate_food_stagnation", "moderate_general", "severe", "medical_referral",
)

# 13 个核心题；(题干, {选项: (下一题, 得分)})
CORE: dict[str, tuple[str, dict[str, tuple[str, int]]]] = {
    "A": ("是否常感食欲不振？", {"yes": ("B", 0), "no": ("C", 0)}),
    "B": ("饭后是否腹胀/嗳气？", {"yes": ("D", 0), "no": ("E", 0)}),
    "C": ("是否常有口苦/口黏？", {"yes": ("F", 0), "no": ("G", 0)}),
    "D": ("大便是否溏稀/粘马桶？", {"yes": ("H", 0), "no": ("I", 0)}),
    "E": ("是否易疲劳/气短？", {"yes": ("J", 0), "no": ("K", 0)}),
    "F": ("是否怕冷/手脚冰凉？", {"yes": ("end", 2), "no": ("end", 1)}),
    "G": ("是否便秘/大便干结？", {"yes": ("N", 0), "no": ("O", 0)}),
    "H": ("舌苔是否白厚腻？", {"yes": ("end", 2), "no": ("end", 1)}),
    "I": ("是否易生气/胁胀？", {"yes": ("end", 1), "no": ("end", 0)}),
    "J": ("是否怕冷/喜热饮？", {"yes": ("end", 2), "no": ("end", 1)}),
    "K": ("是否口干/喜冷饮？", {"yes": ("end", 2), "no": ("end", 1)}),
    "N": ("舌苔是否黄腻？", {"yes": ("end", 2), "no": ("end", 1)}),
    "O": ("是否近期体重下降？", {"yes": ("medical", 0), "no": ("end", 0)}),
}

# 伴随题派生条件；key 是答案里的稳定键（下标会随路径变，不能用 acc:0/1/2）
ACCOMPANY: tuple[tuple[str, str, str], ...] = (
    ("acc:sweat", "JFE", "是否易出汗（尤其饭后）？"),
    ("acc:sleep", "CGN", "是否失眠/多梦？"),
    ("acc:mood", "BDH", "是否近期情绪低落？"),
)

SUPPLEMENT: tuple[tuple[str, str], ...] = (
    # 题干必须带具体所指，否则「是/否」没有意义。旧项目原题即此写法。
    ("sleep", "最近是否有易醒 / 多梦 / 失眠？"),
    ("mood", "最近是否容易焦虑 / 情绪低落？"),
)

BASIC_KEYS = {"organic", "gender"}
YES_NO = {"yes", "no"}
ANSWER_KEYS = BASIC_KEYS | set(CORE) | {k for k, _, _ in ACCOMPANY} | {
    k for k, _ in SUPPLEMENT
}


def _question(step: str, key: str, title: str) -> dict:
    return {
        "step": step,
        "question": {
            "key": key,
            "title": title,
            "options": [
                {"value": "yes", "label": "是"},
                {"value": "no", "label": "否"},
            ],
        },
    }


def _walk_core(answers: dict[str, str]) -> tuple[list[str], int, str | None, str | None]:
    """返回 (path, 核心得分, 终止原因, 待答题)。终止原因: end / medical / None。"""
    path: list[str] = []
    score = 0
    current = "A"
    while current in CORE:
        if current not in answers:
            return path, score, None, current
        value = answers[current]
        _title, options = CORE[current]
        if value not in options:
            raise ValueError(f"option: {current}={value!r} 不是合法选项")
        nxt, points = options[value]
        path.append(current)
        score += points
        if nxt in ("end", "medical"):
            return path, score, nxt, None
        current = nxt
    return path, score, "end", None


def _accompany_for(path: list[str]) -> list[tuple[str, str]]:
    joined = "".join(path)
    return [(key, title) for key, chars, title in ACCOMPANY
            if any(c in joined for c in chars)]


def _conclude(total: int, path: list[str]) -> dict:
    joined = "".join(path)
    if total <= 2:
        conclusion, subtype, key = "正常脾胃", "", "normal"
    elif total <= 5:
        conclusion, subtype, key = "轻度失调（脾虚湿困/食滞初期）", "", "mild"
    elif total <= 8:
        conclusion = "中度失调"
        if any(c in joined for c in "JF"):
            subtype, key = "脾胃虚寒", "moderate_spleen_cold"
        elif any(c in joined for c in "CGN"):
            # 实测不可达：唯一路径 A→C→G→N 最高 5 分，进不了中度。保留分支。
            subtype, key = "湿热蕴脾", "moderate_damp_heat"
        elif any(c in joined for c in "BDI"):
            subtype, key = "食滞胃脘", "moderate_food_stagnation"
        else:
            subtype, key = "", "moderate_general"   # 兜底，目前不可达
    else:
        # 实测不可达：总分上限 6。保留分支以防阈值调整。
        conclusion, subtype, key = "重度失调", "", "severe"
    return {
        "total_score": total,
        "conclusion": conclusion,
        "subtype": subtype,
        "advice_key": key,
        "path": path,
        # severe / moderate_damp_heat / moderate_general 实测不可达，
        # 保留分支与文案，不要用"删死代码"的方式清理（阈值属于量表定义）。
        "unreachable": key in ("severe", "moderate_damp_heat", "moderate_general"),
    }


def _medical_referral(path: list[str]) -> dict:
    result = _conclude(0, path)
    result.update({
        "conclusion": "疑似器质性疾病",
        "subtype": "",
        "advice_key": "medical_referral",
        "unreachable": False,
    })
    return {"step": "done", "done": True, "result": result}


def advance(answers: dict[str, str]) -> dict[str, Any]:
    """根据累计答案推导下一步；答案齐了就落结论（**不在这里写库**）。"""
    answers = {k: v for k, v in answers.items() if v not in ("", None)}

    for key, value in answers.items():
        if key not in ANSWER_KEYS:
            raise ValueError(f"unknown: 未知题目 {key!r}")
        if value not in YES_NO:
            raise ValueError(f"option: {key}={value!r} 只能是 yes/no")

    # 1. 基础信息
    if "organic" not in answers:
        return _question("basic", "organic", "是否有器质性疾病、近期手术或长期服药？")
    if answers["organic"] == "yes":
        return _medical_referral([])

    # 2. 核心题：只接受"走得路径上"的题号
    allowed = {"A"}
    probe = "A"
    while probe in CORE and probe in answers:
        options = CORE[probe][1]
        if answers[probe] not in options:
            raise ValueError(f"option: {probe}={answers[probe]!r} 不是合法选项")
        nxt, _ = options[answers[probe]]
        if nxt in ("end", "medical"):
            break
        allowed.add(nxt)
        probe = nxt
    stray = [k for k in answers if k in CORE and k not in allowed]
    if stray:
        raise ValueError(f"unreachable: 走不到的题号 {stray}")

    path, core_score, reason, pending = _walk_core(answers)
    if reason is None:
        # pending 是「走到但没有答案」的那一题，不是已答最后一题
        current = pending or "A"
        return _question("core", current, CORE[current][0])
    if reason == "medical":
        return _medical_referral(path)

    # 3. 伴随症状（路径派生，数量随核心答案变化；多余答案忽略）
    for key, title in _accompany_for(path):
        if key not in answers:
            return _question("accompany", key, title)

    # 4. 快速补充
    for key, title in SUPPLEMENT:
        if key not in answers:
            return _question("supplement", key, title)

    # 5. 计分：核心 + 伴随（每组 1 分）+ 补充（每题 1 分）
    joined = "".join(path)
    total = core_score
    total += sum(1 for _key, chars, _title in ACCOMPANY
                 if any(c in joined for c in chars)
                 and answers.get(_key) == "yes")
    total += sum(1 for key, _title in SUPPLEMENT if answers.get(key) == "yes")
    return {"step": "done", "done": True, "result": _conclude(total, path)}


def possible_totals() -> set[int]:
    """穷举全部可达总分，供测试守护"上限 6"这条约束。"""
    import itertools

    totals: set[int] = set()
    cores: list[tuple[list[str], int]] = []
    frontier: list[tuple[str, list[str], int]] = [("A", [], 0)]
    while frontier:
        qid, path, score = frontier.pop()
        for value, (nxt, points) in CORE[qid][1].items():
            if nxt in ("end", "medical"):
                cores.append((path + [qid], score + points))
            else:
                frontier.append((nxt, path + [qid], score + points))
    for path, core_score in cores:
        acc_count = len(_accompany_for(path))
        for acc in itertools.product(("yes", "no"), repeat=acc_count):
            for sup in itertools.product(("yes", "no"), repeat=2):
                totals.add(core_score + acc.count("yes") + sup.count("yes"))
    return totals
