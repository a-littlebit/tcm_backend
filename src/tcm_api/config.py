"""API 层配置：只放传输、认证与存储，不放推理参数（那些在 tcm_inference.Settings）。"""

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

    # 前端构建产物目录；None 表示不托管（开发用 vite dev，演示用单端口）
    web_dir: Path | None = None

    # 前端构建产物目录；None 表示不托管（开发用 vite dev，演示用单端口）
    web_dir: Path | None = None

    # 认证
    jwt_secret: str = ""
    jwt_ttl_hours: int = 12
    min_password_len: int = 8

    @property
    def session_db(self) -> Path:
        return self.data_dir / "sessions.db"

    @property
    def app_db(self) -> Path:
        return self.data_dir / "app.db"

    @property
    def web_index(self) -> Path | None:
        if self.web_dir is None:
            return None
        index = Path(self.web_dir) / "index.html"
        return index if index.exists() else None

    @property
    def web_index(self) -> Path | None:
        if self.web_dir is None:
            return None
        index = Path(self.web_dir) / "index.html"
        return index if index.exists() else None

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)

    def require_jwt_secret(self) -> str:
        """返回签名密钥；未配置就报错。

        不给随机兜底：随机密钥下每次重启所有 token 静默失效，排查会非常迷惑。
        宁可起不来。
        """
        if not self.jwt_secret or len(self.jwt_secret) < 16:
            raise ValueError(
                "未配置 TCM_API_JWT_SECRET（至少 16 字符）。"
                '可用 python -c "import secrets;print(secrets.token_urlsafe(48))" 生成'
            )
        return self.jwt_secret
