from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from environment variables / the .env file."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # General
    APP_NAME: str = "VoltCare"
    ENVIRONMENT: str = "development"
    PUBLIC_BASE_URL: str = "http://localhost:8000"
    CORS_ORIGINS: str = "http://localhost:5173"

    # Database
    DATABASE_URL: str = "postgresql+psycopg2://voltcare:voltcare@localhost:5432/voltcare"

    # Auth
    JWT_SECRET: str = "change-me"
    JWT_EXPIRE_MINUTES: int = 720
    ADMIN_EMAIL: str = "admin@voltcare.fr"
    ADMIN_PASSWORD: str = "ChangeMe123!"

    # LLM
    LLM_PROVIDER: str = "mock"  # anthropic | openai | mock
    ANTHROPIC_API_KEY: str = ""
    ANTHROPIC_CHAT_MODEL: str = "claude-haiku-5-5"
    ANTHROPIC_ANALYSIS_MODEL: str = "claude-sonnet-5-5"
    OPENAI_API_KEY: str = ""
    OPENAI_CHAT_MODEL: str = "gpt-4o-mini"
    OPENAI_ANALYSIS_MODEL: str = "gpt-4o"

    # Agent
    AGENT_LANGUAGE: str = "fr"
    AGENT_VOICE: str = "Polly.Lea-Neural"
    HUMAN_TRANSFER_NUMBER: str = ""
    AGENT_MAX_TURNS: int = 12

    # Twilio
    TWILIO_ACCOUNT_SID: str = ""
    TWILIO_AUTH_TOKEN: str = ""
    TWILIO_PHONE_NUMBER: str = ""
    TWILIO_VALIDATE_SIGNATURE: bool = True
    RECORD_CALLS: bool = True

    # Email
    MANAGER_EMAIL: str = "farwamotez@gmail.com"
    SMTP_HOST: str = "smtp.gmail.com"
    SMTP_PORT: int = 587
    SMTP_USER: str = ""
    SMTP_PASSWORD: str = ""
    SMTP_FROM: str = "VoltCare AI <no-reply@voltcare.fr>"
    SMTP_USE_TLS: bool = True

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.CORS_ORIGINS.split(",") if o.strip()]

    @property
    def twilio_language(self) -> str:
        return "fr-FR" if self.AGENT_LANGUAGE == "fr" else "en-US"


@lru_cache
def get_settings() -> Settings:
    return Settings()
