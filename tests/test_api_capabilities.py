"""能力探测：云端恒不支持舌象。"""

import pytest

from api_support import make_client, make_container


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.mark.anyio
async def test_capabilities_reports_no_tongue(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    from tcm_api.app import create_app

    app = create_app(container=container)

    async with make_client(app) as client:
        response = await client.get("/api/v1/capabilities")

    assert response.status_code == 200
    body = response.json()
    assert body["backend"] == "inference"
    assert body["tongue"]["available"] is False
    assert body["tongue"]["reason"] == "remote_unsupported"
    assert body["tongue"]["schema_version"] == "tongue_atoms.v1"
    container.close()
