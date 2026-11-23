"""运行期配置：全部走环境变量（前缀 ``TCM_``），凭据不落文件。"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TCM_", env_file=".env", extra="ignore")

    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str = "neo4j"

    embed_backend: str = "onnx"
    embed_model: str = "BAAI/bge-small-zh-v1.5"
    embed_onnx_path: str = "./artifacts/bge-small-zh-v1.5.onnx"

    llm_model: str = "kimi-k3.1-pro"
    llm_base_url: str = ""
    llm_api_key_env: str = "DASHSCOPE_API_KEY"

    artifact_dir: str = "./artifacts"
    bundle_dir: str = "./bundle"
