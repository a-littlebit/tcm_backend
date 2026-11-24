"""注册、登录、当前用户。"""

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


async def _register(client, username="doctor_li", password="pass12345"):
    return await client.post("/api/v1/auth/register", json={
        "username": username, "password": password, "display_name": "李医生",
    })


async def _login(client, username="doctor_li", password="pass12345"):
    return await client.post("/api/v1/auth/login", json={
        "username": username, "password": password,
    })


@pytest.mark.anyio
async def test_register_then_login(app) -> None:
    async with make_client(app) as client:
        created = await _register(client)
        assert created.status_code == 201
        body = created.json()["user"]
        assert body["username"] == "doctor_li"
        assert body["display_name"] == "李医生"
        assert "password_hash" not in body
        assert "access_token" not in created.json()     # 注册不发 token

        logged_in = await _login(client)
        assert logged_in.status_code == 200
        payload = logged_in.json()
        assert payload["token_type"] == "bearer"
        assert payload["access_token"]
        assert payload["expires_at"]
        assert payload["user"]["username"] == "doctor_li"


@pytest.mark.anyio
async def test_duplicate_username_is_409(app) -> None:
    async with make_client(app) as client:
        await _register(client)
        second = await _register(client)

    assert second.status_code == 409
    assert second.json()["error"]["code"] == "username_taken"


@pytest.mark.anyio
async def test_weak_password_is_400(app) -> None:
    async with make_client(app) as client:
        response = await _register(client, password="short")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "weak_password"


@pytest.mark.anyio
async def test_bad_username_is_400(app) -> None:
    async with make_client(app) as client:
        response = await _register(client, username="a b")

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_username"


@pytest.mark.anyio
async def test_wrong_password_is_401(app) -> None:
    async with make_client(app) as client:
        await _register(client)
        response = await _login(client, password="wrong12345")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


@pytest.mark.anyio
async def test_unknown_user_is_also_invalid_credentials(app) -> None:
    """不泄露「用户是否存在」。"""
    async with make_client(app) as client:
        response = await _login(client, username="nobody")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_credentials"


@pytest.mark.anyio
async def test_me_returns_current_user(app) -> None:
    async with make_client(app) as client:
        await _register(client)
        token = (await _login(client)).json()["access_token"]
        response = await client.get(
            "/api/v1/auth/me", headers={"Authorization": f"Bearer {token}"}
        )

    assert response.status_code == 200
    assert response.json()["user"]["username"] == "doctor_li"
