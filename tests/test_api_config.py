from pathlib import Path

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
