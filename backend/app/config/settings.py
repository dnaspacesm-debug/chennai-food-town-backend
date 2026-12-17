from functools import lru_cache
from pathlib import Path

from pydantic import AliasChoices, Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE_PATH = BACKEND_DIR / ".env"


class Settings(BaseSettings):
    """Application settings loaded from environment variables and backend/.env."""

    MONGODB_URL: str = Field(
        ...,
        validation_alias=AliasChoices("MONGODB_URL", "MONGODB_URI"),
        description="MongoDB connection URI.",
    )
    DATABASE_NAME: str = Field(
        ...,
        min_length=1,
        description="Target MongoDB database name.",
    )
    MONGODB_SERVER_SELECTION_TIMEOUT_MS: int = Field(
        default=5000,
        ge=100,
        description="Timeout in milliseconds for PyMongo server selection.",
    )
    SMTP_SENDER_EMAIL: str = Field(
        default="dna.space.sm@gmail.com",
        description="Default sender email address for monthly billing statements.",
    )
    SMTP_HOST: str = Field(
        default="smtp.gmail.com",
        description="SMTP server host.",
    )
    SMTP_PORT: int = Field(
        default=587,
        ge=1,
        le=65535,
        description="SMTP server port (STARTTLS).",
    )
    SMTP_APP_PASSWORD: str = Field(
        default="",
        description="16-character Gmail App Password for SMTP authentication.",
    )
    AUTH_SECRET_KEY: str = Field(
        default="cft-pms-hmac-secret-2026-change-in-prod",
        description="HMAC-SHA256 secret key for stateless bearer tokens.",
    )
    AUTH_TOKEN_TTL_SECONDS: int = Field(
        default=604800,
        ge=300,
        description="Token lifetime in seconds (default 7 days).",
    )
    FRONTEND_ORIGIN: str = Field(
        default="",
        description="Comma-separated list of allowed CORS frontend origins.",
    )

    model_config = SettingsConfigDict(
        env_file=ENV_FILE_PATH,
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )


@lru_cache
def get_settings() -> Settings:
    """Return the cached application Settings instance."""
    return Settings()


settings = get_settings()

