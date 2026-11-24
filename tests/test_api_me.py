"""个人资料：改显示名、改密码。"""

import pytest

from tcm_api.app import create_app

from api_support import make_client, make_container


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
def app(fake_deps, tmp_path):
    container = make_container(fake_deps, tmp_path)
    application = create_app(container=container)
    yield application
    container.close()


async def _login(client, password="pass12345"):
    await client.post("/api/v1/auth/register", json={
        "username": "doctor_li", "password": "pass12345", "display_name": "李医生",
    })
    token = (await client.post("/api/v1/auth/login", json={
        "username": "doctor_li", "password": password,
    })).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.anyio
async def test_update_display_name(app) -> None:
    async with make_client(app) as client:
        headers = await _login(client)
        response = await client.patch(
            "/api/v1/me", json={"display_name": "李大夫"}, headers=headers
        )
        me = await client.get("/api/v1/auth/me", headers=headers)

    assert response.status_code == 200
    assert response.json()["user"]["display_name"] == "李大夫"
    assert me.json()["user"]["display_name"] == "李大夫"


@pytest.mark.anyio
async def test_change_password_then_login_with_new(app) -> None:
    async with make_client(app) as client:
        headers = await _login(client)
        response = await client.post(
            "/api/v1/me/password",
            json={"old_password": "pass12345", "new_password": "newpass12345"},
            headers=headers,
        )
        new_login = await client.post("/api/v1/auth/login", json={
            "username": "doctor_li", "password": "newpass12345",
        })
        old_login = await client.post("/api/v1/auth/login", json={
            "username": "doctor_li", "password": "pass12345",
        })

    assert response.status_code == 200
    assert new_login.status_code == 200
    assert old_login.status_code == 401


@pytest.mark.anyio
async def test_wrong_old_password_is_401(app) -> None:
    async with make_client(app) as client:
        headers = await _login(client)
        response = await client.post(
            "/api/v1/me/password",
            json={"old_password": "wrong12345", "new_password": "newpass12345"},
            headers=headers,
        )

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


@pytest.mark.anyio
async def test_weak_new_password_is_400(app) -> None:
    async with make_client(app) as client:
        headers = await _login(client)
        response = await client.post(
            "/api/v1/me/password",
            json={"old_password": "pass12345", "new_password": "short"},
            headers=headers,
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "weak_password"


@pytest.mark.anyio
async def test_same_password_is_409(app) -> None:
    async with make_client(app) as client:
        headers = await _login(client)
        response = await client.post(
            "/api/v1/me/password",
            json={"old_password": "pass12345", "new_password": "pass12345"},
            headers=headers,
        )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "password_unchanged"


@pytest.mark.anyio
async def test_me_requires_token(app) -> None:
    async with make_client(app) as client:
        response = await client.patch("/api/v1/me", json={"display_name": "x"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_bearer"
