from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL


class Settings(BaseSettings):
    APP_NAME: str = "CHA-BAGAN OPS AI"
    DEBUG: bool = False

    DB_HOST: str = "db"
    DB_PORT: int = 5432
    DB_USER: str = "postgres"
    DB_PASSWORD: SecretStr = SecretStr(secret_value="postgres")
    DB_NAME: str = "cha_bagan_ops"
    DB_SCHEMA: str = "cha_bagan_ops"

    CORS_ORIGINS: str = "http://localhost:3000"

    # Adapter selectors (Section 19: swappable by configuration only)
    TELEMETRY_ADAPTER: str = "fixture"
    REASONING_ADAPTER: str = "gemini"
    REMEDIATION_ADAPTER: str = "simulated"
    GITOPS_REPO_DIR: str = ".."
    FIXTURES_DIR: str = "../fixtures"
    OUTBOX_WEBHOOK_URL: str = ""
    OUTBOX_MAX_ATTEMPTS: int = 3

    # Live observability backends (used when TELEMETRY_ADAPTER=live)
    PROMETHEUS_URL: str = "http://prometheus:9090"
    LOKI_URL: str = "http://loki:3100"
    TEMPO_URL: str = "http://tempo:3200"
    INSTANCE_ID: str = "api-1"

    GEMINI_API_KEY: SecretStr = SecretStr(secret_value="your_gemini_api_key_here")
    GEMINI_MODEL: str = "gemini-2.5-flash"

    @property
    def DATABASE_URL(self) -> URL:
        return URL.create(
            drivername="postgresql+asyncpg",
            username=self.DB_USER,
            password=self.DB_PASSWORD.get_secret_value(),
            host=self.DB_HOST,
            port=self.DB_PORT,
            database=self.DB_NAME,
        )

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
