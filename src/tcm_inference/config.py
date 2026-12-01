"""运行期配置：全部走环境变量（前缀 ``TCM_``），凭据不落文件。"""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="TCM_", env_file=".env", extra="ignore")

    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str = ""
    neo4j_database: str = "neo4j"
    # 知识后端：neo4j（图查询，含子图预览）或 memory（直接读发布包，省掉 Neo4j）。
    # 2C2G 单机演示用 memory：图预览接口会返回 503，其余辨证/召回/安全完全一致。
    graph_backend: str = "neo4j"

    embed_backend: str = "onnx"
    embed_model: str = "BAAI/bge-small-zh-v1.5"
    embed_onnx_path: str = "./artifacts/bge-small-zh-v1.5/model.onnx"

    llm_model: str = "kimi-k3.1-pro"
    llm_base_url: str = ""
    llm_api_key_env: str = "DASHSCOPE_API_KEY"
    # 默认关闭思考：2C2G 上开启后 completion token 会膨胀（实测单次原子识别 1848）。
    llm_disable_thinking: bool = True

    artifact_dir: str = "./artifacts"
    bundle_dir: str = "./bundle"
