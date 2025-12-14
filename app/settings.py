from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, HttpUrl, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "production"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="forbid",
    )

    environment: Environment = Field(default="development", alias="APP_ENV")

    log_level: str = Field(default="INFO", alias="LOG_LEVEL")

    ollama_base_url: HttpUrl = Field(alias="OLLAMA_BASE_URL")
    ollama_api_key: str = Field(min_length=1, alias="OLLAMA_API_KEY")
    ollama_model: str = Field(min_length=1, alias="OLLAMA_MODEL")

    uvicorn_port: int = Field(default=8000, ge=1, le=65535, alias="PORT")

    @field_validator("log_level")
    @classmethod
    def _validate_log_level(cls, v: str) -> str:
        lvl = v.strip().upper()
        allowed = {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}
        if lvl not in allowed:
            raise ValueError(f"LOG_LEVEL must be one of {sorted(allowed)}")
        return lvl

    @field_validator("ollama_base_url")
    @classmethod
    def _validate_ollama_base_url(cls, v: HttpUrl) -> HttpUrl:
        if not str(v).rstrip("/").endswith("/v1"):
            raise ValueError("OLLAMA_BASE_URL must end with '/v1'")
        return v

    @property
    def uvicorn_reload(self) -> bool:
        return self.environment == "development"

    @property
    def uvicorn_host(self) -> str:
        return "127.0.0.1" if self.environment == "development" else "0.0.0.0"

    @property
    def uvicorn_workers(self) -> int | None:
        return 4 if self.environment == "production" else None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
