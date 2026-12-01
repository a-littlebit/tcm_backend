from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from tcm_api.container import Container, _build_repo
from tcm_api.deps import Doctor, current_doctor
from tcm_api.errors import install_handlers
from tcm_api.security import encode_token
from tcm_inference.config import Settings

SECRET = "test-secret-at-least-32-characters-long"


def _app(container: Container) -> FastAPI:
    app = FastAPI()
    install_handlers(app)
    app.state.container = container

    @app.get("/whoami")
    def whoami(doctor: Doctor = Depends(current_doctor)) -> dict:
        return {"id": doctor.id, "name": doctor.name, "username": doctor.username}

    return app


def _client_and_user(tmp_path, fake_repo):
    container = Container.build_for_tests(
        repo=fake_repo, data_dir=tmp_path, jwt_secret=SECRET
    )
    user = container.db.create_user("doctor_li", "hash", "李医生")
    return container, user


def test_container_builds_store_and_db(tmp_path, fake_repo) -> None:
    container = Container.build_for_tests(
        repo=fake_repo, data_dir=tmp_path, jwt_secret=SECRET
    )

    assert container.store is not None
    assert container.db.schema_version() == 5
    assert container.llm is None
    assert container.store.get("s1").values()["inference"].stage == "created"
    container.close()


def test_bearer_token_yields_doctor(tmp_path, fake_repo) -> None:
    container, user = _client_and_user(tmp_path, fake_repo)
    client = TestClient(_app(container), raise_server_exceptions=False)
    token, _ = encode_token(user["id"], "doctor_li", SECRET)

    response = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 200
    assert response.json() == {
        "id": user["id"], "name": "李医生", "username": "doctor_li",
    }
    container.close()


def test_missing_header_is_401(tmp_path, fake_repo) -> None:
    container, _ = _client_and_user(tmp_path, fake_repo)
    client = TestClient(_app(container), raise_server_exceptions=False)

    response = client.get("/whoami")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "missing_bearer"
    container.close()


def test_bad_token_is_401(tmp_path, fake_repo) -> None:
    container, _ = _client_and_user(tmp_path, fake_repo)
    client = TestClient(_app(container), raise_server_exceptions=False)

    response = client.get("/whoami", headers={"Authorization": "Bearer garbage"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"
    container.close()


def test_token_for_deleted_user_is_401(tmp_path, fake_repo) -> None:
    """token 合法但用户已不存在：不能放行。"""
    container, _ = _client_and_user(tmp_path, fake_repo)
    client = TestClient(_app(container), raise_server_exceptions=False)
    token, _ = encode_token("no-such-user", "ghost", SECRET)

    response = client.get("/whoami", headers={"Authorization": f"Bearer {token}"})

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "invalid_token"
    container.close()


def test_container_requires_secret(tmp_path, fake_repo) -> None:
    import pytest

    with pytest.raises(ValueError, match="TCM_API_JWT_SECRET"):
        Container.build_for_tests(repo=fake_repo, data_dir=tmp_path, jwt_secret="")


def test_graph_backend_defaults_to_neo4j() -> None:
    assert Settings().graph_backend == "neo4j"


def test_graph_backend_memory_skips_neo4j(monkeypatch) -> None:
    """2C2G 部署用内存仓：不构造 Neo4j 驱动，直接读发布包。"""
    built: dict = {}

    class FakeMemory:
        def __init__(self, root) -> None:
            built["root"] = root

    monkeypatch.setattr("tcm_inference.graph.memory.InMemoryRepository", FakeMemory)

    repo = _build_repo(Settings(bundle_dir="/bundle", graph_backend="memory"))

    assert isinstance(repo, FakeMemory)
    assert built["root"] == "/bundle"


def test_graph_backend_defaults_to_neo4j() -> None:
    assert Settings().graph_backend == "neo4j"


def test_graph_backend_memory_skips_neo4j(monkeypatch) -> None:
    """2C2G 部署用内存仓：不构造 Neo4j 驱动，直接读发布包。"""
    built: dict = {}

    class FakeMemory:
        def __init__(self, root) -> None:
            built["root"] = root

    monkeypatch.setattr("tcm_inference.graph.memory.InMemoryRepository", FakeMemory)

    repo = _build_repo(Settings(bundle_dir="/bundle", graph_backend="memory"))

    assert isinstance(repo, FakeMemory)
    assert built["root"] == "/bundle"
