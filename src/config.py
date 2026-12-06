"""Centralized configuration loaded from environment variables or .env."""

from functools import lru_cache
from urllib.parse import quote_plus

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application, Couchbase KV, and PostgreSQL connection settings."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Couchbase KV settings
    couchbase_host: str = "localhost"
    couchbase_username: str = "Administrator"
    couchbase_password: str = "password123"
    couchbase_bucket: str = "sessions"

    # PostgreSQL settings
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_user: str = "postgres"
    postgres_password: str = "password123"
    postgres_db: str = "sessions"

    # Shared session & benchmark settings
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

    @property
    def postgres_dsn(self) -> str:
        """Return a PostgreSQL libpq connection URI for psycopg."""
        user = quote_plus(self.postgres_user)
        password = quote_plus(self.postgres_password)
        db = quote_plus(self.postgres_db)
        return f"postgresql://{user}:{password}@{self.postgres_host}:{self.postgres_port}/{db}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
