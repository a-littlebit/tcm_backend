"""舌象契约 payload → 推理证据。

tongue 只输出契约化的 JSON（``tongue_atoms.v1``），payload 本身不含 ``source``：
证据来源（模型 / 仪器 / 医生）由调用方在注入时指定，默认 ``tongue_model``。

三态语义严格区分：

- ``present``：模型看过并且检出，生成一条 :class:`Evidence`；
- ``absent``：模型看过但未见，**不生成证据**（阴性不是阳性原子）；
- ``not_assessed``：没有评估（无输出头、cap<=0 或被质量门控拒收），不生成证据。

``confidence`` 原样透传，``model_version`` 取 payload 的 ``model_versions.axes``，
用于疗效回溯按模型版本分组。契约校验失败抛 :class:`ContractError`（``ValueError``
子类），调用方据此返回 4xx 或拒绝注入。
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping

from .domain.evidence import Evidence

SCHEMA_VERSION = "tongue_atoms.v1"
STATUSES = frozenset({"present", "absent", "not_assessed"})
DEFAULT_SOURCE = "tongue_model"

_ATOM_ID = re.compile(r"^L1-T[0-9]{3}$")


class ContractError(ValueError):
    """payload 不符合 ``tongue_atoms.v1``：拒绝解析，不做兼容猜测。"""


def _read(source: Mapping[str, Any] | str | Path) -> dict:
    if isinstance(source, Mapping):
        return dict(source)
    path = Path(source)
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ContractError(f"无法读取舌象 payload（{path}）：{exc}") from exc
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ContractError(f"舌象 payload 不是合法 JSON（{path}）：{exc}") from exc
    if not isinstance(data, dict):
        raise ContractError("舌象 payload 顶层必须是对象")
    return data


def _validate(payload: dict) -> tuple[dict[str, str], dict[str, float], str]:
    version = payload.get("schema_version")
    if version != SCHEMA_VERSION:
        raise ContractError(
            f"不支持的 schema_version: {version!r}，只接受 {SCHEMA_VERSION!r}"
        )

    status = payload.get("status")
    if not isinstance(status, dict) or not status:
        raise ContractError("status 必须是非空对象")
    for atom_id, state in status.items():
        if not isinstance(atom_id, str) or not _ATOM_ID.match(atom_id):
            raise ContractError(f"status 的原子 id 不合法: {atom_id!r}")
        if state not in STATUSES:
            raise ContractError(
                f"status[{atom_id!r}] 只能是 present/absent/not_assessed，实际 {state!r}"
            )

    atoms = payload.get("atoms")
    if not isinstance(atoms, list):
        raise ContractError("atoms 必须是数组")
    confidences: dict[str, float] = {}
    for item in atoms:
        if not isinstance(item, dict):
            raise ContractError("atoms 的每一项必须是对象")
        atom_id = item.get("atom_id")
        if not isinstance(atom_id, str) or not _ATOM_ID.match(atom_id):
            raise ContractError(f"atoms 中的原子 id 不合法: {atom_id!r}")
        if not isinstance(item.get("name"), str) or not item["name"]:
            raise ContractError(f"atoms[{atom_id}] 缺少 name")
        confidence = item.get("confidence")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise ContractError(
                f"atoms[{atom_id}] 的 confidence 必须是 0..1 的数字，实际 {confidence!r}"
            )
        confidences[atom_id] = float(confidence)

    model_versions = payload.get("model_versions")
    axes = model_versions.get("axes") if isinstance(model_versions, dict) else None
    if not isinstance(axes, str) or not axes:
        raise ContractError("model_versions.axes 缺失或不是非空字符串")

    quality = payload.get("quality")
    if quality is not None:
        if not isinstance(quality, dict) or quality.get("level") not in {"ok", "warn", "reject"}:
            raise ContractError("quality.level 只能是 ok/warn/reject")

    return status, confidences, axes


def load_tongue_payload(
    payload: Mapping[str, Any] | str | Path,
    *,
    source: str = DEFAULT_SOURCE,
) -> list[Evidence]:
    """把舌头 payload 转成证据列表。

    ``payload`` 可以是已解析的 ``dict``，也可以是 JSON 文件路径。
    只有 ``status == present`` 的原子产生证据，按原子 id 排序保证可复现。
    """
    data = _read(payload)
    status, confidences, axes = _validate(data)

    evidence: list[Evidence] = []
    for atom_id in sorted(status):
        if status[atom_id] != "present":
            continue
        if atom_id not in confidences:
            raise ContractError(f"present 原子缺少 confidence: {atom_id}")
        evidence.append(
            Evidence(
                atom_id=atom_id,
                source=source,  # type: ignore[arg-type]
                confidence=confidences[atom_id],
                model_version=axes,
            )
        )
    return evidence
