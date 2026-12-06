"""Centralized configuration for the Data & Analytics MCP Gateway."""

from functools import lru_cache
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class GatewaySettings(BaseSettings):
    """Runtime settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Database
    admin_database_url: str = Field(
        default="postgresql://postgres:postgres_dev_pass@localhost:5432/analytics",
        description="Admin Postgres URL used only for data ingestion.",
    )
    readonly_database_url: str = Field(
        default="postgresql://analytics_ro:analytics_ro_dev_pass@localhost:5432/analytics",
        description="Least-privilege read-only Postgres URL used at runtime.",
    )

    # HTTP / Auth
    gateway_host: str = "0.0.0.0"
    gateway_port: int = 8000
    gateway_bearer_token: str = Field(
        default="",
        description="Static bearer token required on /mcp requests when auth is enabled.",
    )
    allowed_hosts: str = "localhost:8000,127.0.0.1:8000"

    # SQL guardrails
    sql_max_rows: int = Field(default=100, ge=1, le=1000)
    sql_statement_timeout_ms: int = Field(default=3000, ge=100, le=30000)
    sql_lock_timeout_ms: int = Field(default=1000, ge=100, le=10000)
    allowed_tables: tuple[str, ...] = ("employers",)

    # Embeddings
    embedding_provider: str = "fastembed"
    embedding_model: str = "BAAI/bge-small-en-v1.5"
    embedding_dim: int = 384
    gemini_api_key: str = ""

    @property
    def allowed_hosts_list(self) -> list[str]:
        return [h.strip() for h in self.allowed_hosts.split(",") if h.strip()]


@lru_cache(maxsize=1)
def get_settings() -> GatewaySettings:
    """Return cached gateway settings."""
    return GatewaySettings()
