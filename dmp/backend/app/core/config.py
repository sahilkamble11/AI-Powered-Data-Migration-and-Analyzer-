"""Application settings, loaded from environment variables (see .env.example)."""
from functools import lru_cache
from typing import List

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="DM_", extra="ignore")

    # Used to derive the key that encrypts saved credentials. REQUIRED in real use.
    app_secret: str = ""
    database_url: str = "sqlite:///./data/app.db"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    log_level: str = "INFO"
    log_json: bool = False

    # Timeouts (seconds)
    source_connect_timeout: int = 10
    source_read_timeout: int = 600
    destination_timeout: int = 60
    destination_statement_timeout: int = 1800

    # Transfer defaults / limits
    default_batch_size: int = 10_000
    max_batch_size: int = 500_000
    max_concurrent_jobs: int = 2
    max_retries: int = 3
    retry_backoff_seconds: float = 2.0
    staging_dir: str = "./data/staging"

    # Optional LLM integration. Credentials are server-side only and are never returned by APIs.
    ai_provider: str = "ollama"
    ai_api_key: str = ""
    ai_model: str = "qwen3-vl:2b-instruct"
    ai_base_url: str = "http://localhost:11434"
    ai_temperature: float = 0.2
    ai_timeout: int = 60
    ai_max_tokens: int = 1200

    @field_validator("app_secret")
    @classmethod
    def _strip(cls, v: str) -> str:
        return v.strip()

    @property
    def cors_origin_list(self) -> List[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
