"""医生选方 PATCH：候选解析、阶段/病历门禁、忙检测与审计留痕。"""

import asyncio
from contextlib import suppress

import pytest

from tcm_agent.emr import EmrDocument
from tcm_api.app import create_app
from tcm_inference.domain.state import Stage
from tcm_inference.domain.result import FormulaItem, Result
from tcm_inference.retrieval.ancient import AncientHit

from api_support import make_client, make_container, new_session, sign_in

PRIMARY = "半夏泻心汤"
BACKUP = "理中汤"
BLOCKED = "小柴胡汤"
ANCIENT = "化肝煎"
DISCLAIMER = "原文剂量未校订，不可直接照用。"


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def context(fake_deps, tmp_path):
    container = make_container(fake_deps, tmp_path)
    app = create_app(container=container)
    yield container, app
    container.close()


def _seed_formulated(container, session_id: str, *, with_emr: bool = False) -> None:
    """造一份 FORMULATED 快照，候选含 primary/backup/blocked/已采纳典籍方。"""
    session = container.store.get(session_id)
    state = session.values()["inference"]
    result = Result(
        tier="confirmed",
        primary=(FormulaItem(
            name=PRIMARY, composition=("半夏", "黄连"), dosage="水煎服，日一剂",
        ),),
        backup=(FormulaItem(
            name=BACKUP, composition=("人参", "干姜"), dosage="水煎服，日一剂",
        ),),
        blocked=(FormulaItem(name=BLOCKED, blocks=("孕妇禁忌",)),),
    )
    hit = AncientHit(
        name=ANCIENT, source="《景岳全书》", composition=("青皮 10g",),
        usage="水煎服",
    )
    update = {"inference": state.model_copy(update={
        "stage": Stage.FORMULATED,
        "formulas": result,
        "ancient_selected": (hit,),
    })}
    if with_emr:
        update["emr"] = EmrDocument(prescription="旧病历")
    container.store.graph.update_state(session.config, update)


def _force_stage(container, session_id: str, stage: Stage) -> None:
    session = container.store.get(session_id)
    state = session.values()["inference"].model_copy(update={"stage": stage})
    container.store.graph.update_state(session.config, {"inference": state})


async def _never_ending():
    await asyncio.Event().wait()
    yield  # pragma: no cover - 故意不结束，模拟一轮仍在跑


@pytest.mark.anyio
async def test_select_guideline_primary(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": PRIMARY}, headers=headers,
        )

    assert response.status_code == 200
    selected = response.json()["selected_formula"]
    assert selected == {
        "name": PRIMARY, "source": "guideline", "origin": "primary",
        "composition": ["半夏", "黄连"], "dosage": "水煎服，日一剂",
        "usage": "", "disclaimer": "",
    }


@pytest.mark.anyio
async def test_select_backup_and_ancient(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        backup = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": BACKUP}, headers=headers,
        )
        ancient = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": ANCIENT}, headers=headers,
        )

    assert backup.json()["selected_formula"]["origin"] == "backup"
    selected = ancient.json()["selected_formula"]
    assert selected["name"] == ANCIENT
    assert selected["source"] == "ancient" and selected["origin"] == "ancient"
    assert selected["composition"] == ["青皮 10g"]
    assert selected["usage"] == "水煎服"
    assert selected["disclaimer"] == DISCLAIMER


@pytest.mark.anyio
async def test_reselect_before_emr_is_allowed(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        before = (await client.get(f"/api/v1/sessions/{sid}", headers=headers)).json()
        await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": PRIMARY}, headers=headers,
        )
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": BACKUP}, headers=headers,
        )

    assert response.status_code == 200
    assert response.json()["selected_formula"]["name"] == BACKUP
    assert response.json()["version"] == before["version"] + 2


@pytest.mark.anyio
async def test_selection_bumps_version_and_audits(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        before = (await client.get(f"/api/v1/sessions/{sid}", headers=headers)).json()
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": PRIMARY}, headers=headers,
        )

    assert response.json()["version"] == before["version"] + 1
    audit = container.store.get(sid).values()["inference"].audit
    assert audit[-1].step == "formula"
    assert audit[-1].reason == "selected"
    assert audit[-1].detail == PRIMARY


@pytest.mark.anyio
async def test_rejects_wrong_stage(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        _force_stage(container, sid, Stage.DIAGNOSED)
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": PRIMARY}, headers=headers,
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "stage_not_ready"


@pytest.mark.anyio
async def test_rejects_after_emr(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid, with_emr=True)
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": PRIMARY}, headers=headers,
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "emr_locked"


@pytest.mark.anyio
async def test_rejects_when_busy(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        run = container.hub.start(sid, 1, _never_ending())
        try:
            response = await client.patch(
                f"/api/v1/sessions/{sid}/formula-selection",
                json={"name": PRIMARY}, headers=headers,
            )
        finally:
            run.task.cancel() if run.task else None
            with suppress(asyncio.CancelledError):
                await run.task

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_busy"


@pytest.mark.anyio
async def test_rejects_unknown_formula(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": "不存在的方"}, headers=headers,
        )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_formula"


@pytest.mark.anyio
async def test_blocked_formula_cannot_be_selected(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": BLOCKED}, headers=headers,
        )
        view = (await client.get(f"/api/v1/sessions/{sid}", headers=headers)).json()

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_formula"
    assert view["selected_formula"] is None


@pytest.mark.anyio
async def test_rejects_foreign_session(context) -> None:
    container, app = context
    async with make_client(app) as client:
        headers = await sign_in(client)
        sid = await new_session(client, headers)
        _seed_formulated(container, sid)
        other = await sign_in(client, username="doctor_other")
        response = await client.patch(
            f"/api/v1/sessions/{sid}/formula-selection",
            json={"name": PRIMARY}, headers=other,
        )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"
