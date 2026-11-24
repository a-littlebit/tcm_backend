"""医生改病历：冻结会话也允许，但忙时必须拒。"""

import asyncio

import pytest

from tcm_agent.emr import EmrDocument
from tcm_agent.session import SessionStore, SessionWriteRejected
from tcm_inference.domain.state import Stage


def _store(fake_deps) -> SessionStore:
    return SessionStore(fake_deps, llm=None)


def _doc(**over) -> EmrDocument:
    base = dict(
        chief_complaint="胃痛",
        diagnosis="寒热错杂证",
        prescription="半夏泻心汤",
        generated_at="2026-11-24T21:00:00+00:00",
        version=1,
    )
    base.update(over)
    return EmrDocument(**base)


def test_apply_emr_allowed_when_frozen(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")
    session._graph().update_state(session.config, {
        "emr": _doc(),
        "inference": session.values()["inference"].model_copy(
            update={"stage": Stage.COMPLETED}
        ),
        "version": 2,
    })

    async def run():
        return await session.apply_emr(_doc(advice="饭后温服"))

    view = asyncio.run(run())
    assert view.stage == Stage.COMPLETED.value
    assert view.emr.advice == "饭后温服"
    assert view.emr.edited_at is not None
    assert view.version == 3
    store.close()


def test_apply_emr_without_document_is_rejected(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")

    with pytest.raises(SessionWriteRejected) as info:
        asyncio.run(session.apply_emr(_doc()))

    assert info.value.code == "emr_not_generated"
    store.close()


def test_apply_emr_keeps_generated_at_and_version(fake_deps) -> None:
    store = _store(fake_deps)
    session = store.get("s1")
    session._graph().update_state(session.config, {
        "emr": _doc(version=3),
        "inference": session.values()["inference"],
        "version": 5,
    })

    view = asyncio.run(session.apply_emr(_doc(version=99, chief_complaint="改过的主诉")))

    assert view.emr.version == 3                 # 版本由生成过程维护，编辑不覆盖
    assert view.emr.generated_at == "2026-11-24T21:00:00+00:00"
    assert view.emr.chief_complaint == "改过的主诉"
    store.close()
