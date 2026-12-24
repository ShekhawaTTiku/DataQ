from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

BASE_DIR = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    """Application configuration loaded from the root .env file."""

    model_config = SettingsConfigDict(
        env_file=str(BASE_DIR / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # AI Provider Configuration
    GEMINI_API_KEY: str = ""
    GEMINI_MODEL: str = "gemini-4-hydrogen"
    GEMINI_THINKING_LEVEL: Literal["LOW", "MEDIUM", "HIGH", "XHIGH"] = "MEDIUM"

    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "openai/gpt-oss-120b"

    # LLM Runtime Settings
    LLM_TIMEOUT_SECONDS: int = Field(default=45, ge=1, le=180)
    GROQ_TEMPERATURE: float = 0.0

    # Opt-in Local Offline AI (Ollama)
    OFFLINE_AI_ENABLED: bool = False

    # App & Storage Configuration
    APP_ENV: str = "development"
    DATABASE_URL: str = "sqlite:///./data_quality.db"
    UPLOAD_DIR: str = "./backend/uploads"
    MAX_UPLOAD_MB: int = Field(default=50, ge=1, le=50)

    @staticmethod
    def _is_real_key(value: str) -> bool:
        cleaned = (value or "").strip()
        if not cleaned:
            return False
        lowered = cleaned.lower()
        if lowered.startswith("your_") and lowered.endswith("_here"):
            return False
        return True

    def is_gemini_configured(self) -> bool:
        """Return True if a non-placeholder Gemini API key is present."""
        return self._is_real_key(self.GEMINI_API_KEY)

    def is_groq_configured(self) -> bool:
        """Return True if a non-placeholder Groq API key is present."""
        return self._is_real_key(self.GROQ_API_KEY)

    def get_upload_dir(self) -> Path:
        """Resolve and ensure the upload directory exists."""
        raw = Path(self.UPLOAD_DIR)
        resolved = raw if raw.is_absolute() else (BASE_DIR / raw).resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        return resolved

    def get_database_url(self) -> str:
        """Resolve relative SQLite paths against the project root."""
        prefix = "sqlite:///./"
        if self.DATABASE_URL.startswith(prefix):
            rel_path = self.DATABASE_URL[len(prefix) :]
            abs_path = (BASE_DIR / rel_path).resolve()
            return f"sqlite:///{abs_path.as_posix()}"
        return self.DATABASE_URL


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()


def reload_settings() -> Settings:
    """Clear cache and reload Settings from .env."""
    get_settings.cache_clear()
    return get_settings()
