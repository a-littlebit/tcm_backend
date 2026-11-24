"""web_dir 存在时托管前端；不存在时不影响 API。"""

from fastapi.testclient import TestClient

from tcm_api.app import create_app
from tcm_api.config import ApiSettings

from api_support import make_container


def _settings(tmp_path, web):
    return ApiSettings(
        data_dir=tmp_path, jwt_secret="x" * 32, web_dir=web
    )


def test_spa_fallback_serves_index(fake_deps, tmp_path) -> None:
    web = tmp_path / "web"
    (web / "assets").mkdir(parents=True)
    (web / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    container = make_container(fake_deps, tmp_path)
    app = create_app(settings=_settings(tmp_path, web), container=container)

    with TestClient(app) as client:
        response = client.get("/workspace")

    assert response.status_code == 200
    assert "ok" in response.text
    container.close()


def test_api_routes_win_over_spa(fake_deps, tmp_path) -> None:
    web = tmp_path / "web"
    web.mkdir(parents=True)
    (web / "index.html").write_text("<html>ok</html>", encoding="utf-8")

    container = make_container(fake_deps, tmp_path)
    app = create_app(settings=_settings(tmp_path, web), container=container)

    with TestClient(app) as client:
        response = client.get("/api/v1/sessions")

    assert response.status_code == 401  # API 路由优先，未登录
    container.close()


def test_no_web_dir_means_no_spa(fake_deps, tmp_path) -> None:
    container = make_container(fake_deps, tmp_path)
    app = create_app(settings=_settings(tmp_path, None), container=container)

    with TestClient(app) as client:
        response = client.get("/workspace")

    assert response.status_code == 404
    container.close()
