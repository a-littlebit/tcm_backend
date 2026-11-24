"""API 层配置：只放传输与存储，不放推理参数（那些在 tcm_inference.Settings）。"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="TCM_API_", env_file=".env", extra="ignore"
    )

    data_dir: Path = Path("./var")
    run_ttl_seconds: int = 60
    max_text_chars: int = 2000
    max_buffer_events: int = 2000

    @property
    def session_db(self) -> Path:
        return self.data_dir / "sessions.db"

    @property
    def app_db(self) -> Path:
        return self.data_dir / "app.db"

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
