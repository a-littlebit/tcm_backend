from pathlib import Path

import pytest

from tcm_api.config import ApiSettings


def test_defaults_and_derived_paths(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TCM_API_DATA_DIR", str(tmp_path))
    settings = ApiSettings()

    assert settings.run_ttl_seconds == 60
    assert settings.max_text_chars == 2000
    assert settings.max_buffer_events == 2000
    assert settings.session_db == tmp_path / "sessions.db"
    assert settings.app_db == tmp_path / "app.db"

    settings.ensure_dirs()
    assert Path(tmp_path).is_dir()


def test_auth_settings_have_defaults(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TCM_API_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TCM_API_JWT_SECRET", "s" * 32)
    settings = ApiSettings()

    assert settings.jwt_secret == "s" * 32
    assert settings.jwt_ttl_hours == 12
    assert settings.min_password_len == 8


def test_missing_jwt_secret_is_rejected(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("TCM_API_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("TCM_API_JWT_SECRET", raising=False)

    with pytest.raises(ValueError, match="TCM_API_JWT_SECRET"):
        ApiSettings().require_jwt_secret()
