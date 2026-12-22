"""Application settings read once from environment variables."""

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    anthropic_api_key: str = ""
    data_dir: str = "./data"
    claude_model: str = "claude-opus-5-5"
    claude_timeout_seconds: float = Field(default=60.0, gt=0)
    claude_max_retries: int = Field(default=2, ge=0, le=10)
    claude_max_tokens: int = Field(default=1024, ge=1)
    embedding_model: str = ""
    api_key: str = ""
    max_upload_mb: int = Field(default=10, ge=1)
    top_k: int = Field(default=5, ge=1)
    log_level: str = "INFO"


@lru_cache
def get_settings() -> Settings:
    return Settings()
