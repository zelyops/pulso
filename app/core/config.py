"""Settings loaded from environment variables (.env file in local development)."""
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str  # e.g. postgresql+psycopg://pulso:password@db:5432/pulso
    secret_key: str  # signs session cookies; never commit it
    environment: str = "dev"  # dev | prod
    redis_url: str = "redis://localhost:6379/0"  # event stream between the checker and its consumers
    log_format: str = ""  # json | text; empty = json in prod, text in dev

    # Email alerts. If smtp_host is empty, alerts are only logged.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    alert_from: str = ""  # sender address shown in the email

    # AI incident summaries (Pro plan). If gemini_api_key is empty, summaries are skipped.
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.5-flash-lite"

    @property
    def email_enabled(self) -> bool:
        return bool(self.smtp_host and self.smtp_user and self.smtp_password)


settings = Settings()
