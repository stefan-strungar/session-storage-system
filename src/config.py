"""Centralized configuration loaded from environment variables or .env."""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application and Couchbase connection settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    couchbase_host: str = "localhost"
    couchbase_username: str = "Administrator"
    couchbase_password: str = "password123"
    couchbase_bucket: str = "sessions"
    default_session_ttl: int = 1800
    bulk_chunk_size: int = 500
    connect_timeout_seconds: float = 15.0

    @property
    def connection_string(self) -> str:
        """Return a valid Couchbase SDK connection string."""
        if self.couchbase_host.startswith(("couchbase://", "couchbases://")):
            return self.couchbase_host
        return f"couchbase://{self.couchbase_host}"

    @property
    def rest_base_url(self) -> str:
        """Return Couchbase Web Console / REST API base URL."""
        host = self.couchbase_host.removeprefix("couchbase://").removeprefix("couchbases://")
        host = host.split(":")[0]
        return f"http://{host}:8091"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
