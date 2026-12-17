from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    database_url: str = "sqlite:///./os_learning.db"
    sandbox_image: str = "proj56-os-sandbox:latest"
    sandbox_timeout_sec: int = Field(default=5, ge=1, le=30)
    sandbox_max_concurrency: int = Field(default=4, ge=1, le=32)
    sandbox_scope: str = "standalone"
    sandbox_queue_size: int = Field(default=12, ge=0, le=256)
    submissions_per_ip: int = Field(default=90, ge=1)
    submissions_per_student: int = Field(default=20, ge=1)
    teacher_token: str = ""

    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    llm_timeout_sec: float = Field(default=8, ge=1, le=30)

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")


settings = Settings()
