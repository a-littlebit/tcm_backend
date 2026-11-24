"""错误体只有一种形状：{"error": {"code", "message", "detail"}}。"""

from fastapi import FastAPI
from fastapi.testclient import TestClient

from tcm_api.errors import ApiError, error_body, install_handlers


def _app() -> FastAPI:
    app = FastAPI()
    install_handlers(app)

    @app.get("/boom")
    def boom():
        raise ApiError(409, "session_busy", "本会话还有一轮未结束")

    @app.get("/unknown")
    def unknown():
        raise RuntimeError("不该泄露的堆栈")

    @app.get("/items/{item_id}")
    def item(item_id: int):
        return {"item_id": item_id}

    return app


def test_error_body_shape() -> None:
    assert error_body("x", "y") == {
        "error": {"code": "x", "message": "y", "detail": {}}
    }


def test_api_error_maps_to_status_and_body() -> None:
    client = TestClient(_app(), raise_server_exceptions=False)
    response = client.get("/boom")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_busy"


def test_validation_error_is_unified() -> None:
    client = TestClient(_app(), raise_server_exceptions=False)
    response = client.get("/items/abc")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_request"


def test_unexpected_exception_hides_details() -> None:
    client = TestClient(_app(), raise_server_exceptions=False)
    response = client.get("/unknown")

    assert response.status_code == 500
    body = response.json()
    assert body["error"]["code"] == "internal"
    assert "Traceback" not in body["error"]["message"]
