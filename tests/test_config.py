from tcm_inference.config import Settings


def test_env_override(monkeypatch):
    monkeypatch.setenv("TCM_NEO4J_URI", "bolt://10.0.0.5:7687")
    monkeypatch.setenv("TCM_NEO4J_PASSWORD", "s3cret")
    settings = Settings()
    assert settings.neo4j_uri == "bolt://10.0.0.5:7687"
    assert settings.neo4j_password == "s3cret"


def test_defaults(monkeypatch):
    monkeypatch.delenv("TCM_EMBED_BACKEND", raising=False)
    monkeypatch.delenv("TCM_LLM_MODEL", raising=False)
    settings = Settings()
    assert settings.embed_backend == "onnx"
    assert settings.llm_model.strip()
    assert settings.neo4j_database
    assert settings.bundle_dir
