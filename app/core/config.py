"""Configuration centralisée chargée depuis variables d'environnement."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, PostgresDsn, RedisDsn, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration applicative — source unique de vérité."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ---- Environnement ----------------------------------------------------
    ENVIRONMENT: Literal["development", "staging", "production"] = "development"
    LOG_LEVEL: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    DEBUG: bool = False

    APP_NAME: str = "BRVM Platform"
    APP_VERSION: str = "0.1.0"
    API_PREFIX: str = "/api/v1"

    # ---- Database ---------------------------------------------------------
    DATABASE_URL: PostgresDsn = Field(
        default="postgresql+asyncpg://brvm:changeme@localhost:5432/brvm",  # type: ignore[arg-type]
        description="DSN PostgreSQL asyncpg",
    )
    DATABASE_POOL_SIZE: int = 10
    DATABASE_MAX_OVERFLOW: int = 5
    DATABASE_POOL_TIMEOUT: int = 30
    DATABASE_ECHO_SQL: bool = False

    # ---- Redis ------------------------------------------------------------
    REDIS_URL: RedisDsn = Field(
        default="redis://:changeme@localhost:6379/0",  # type: ignore[arg-type]
        description="DSN Redis",
    )

    # ---- JWT --------------------------------------------------------------
    JWT_SECRET_KEY: str = Field(default="CHANGE_ME_IN_PRODUCTION", min_length=16)
    JWT_ALGORITHM: str = "HS256"
    JWT_ACCESS_TOKEN_EXPIRE_MINUTES: int = 15
    JWT_REFRESH_TOKEN_EXPIRE_DAYS: int = 7

  # ---- LLM (resumes d'actualites et explications) -----------------------
    # auto   : essaie Ollama en local, bascule sur Groq s'il est absent
    # ollama : local uniquement (aucun quota, aucune donnee ne sort)
    # groq   : distant uniquement
    LLM_PROVIDER: Literal["auto", "ollama", "groq", "huggingface"] = "auto"

    # Modele local via Ollama (https://ollama.com)
    OLLAMA_URL: str = "http://localhost:11434"
    OLLAMA_MODEL: str = "qwen2.5:14b"
    # Duree pendant laquelle Ollama garde le modele en memoire. Sans cela il
    # le decharge apres 5 minutes et le resume suivant paie le rechargement
    # (166 s au lieu de 45 s mesurees sur qwen2.5:14b).
    OLLAMA_KEEP_ALIVE: str = "30m"
    # Delai maximal d'un appel local : un modele qui deborde sur le CPU peut
    # mettre plusieurs minutes.
    OLLAMA_TIMEOUT_SECONDS: int = 300

    GROQ_API_KEY: str = ""
    GROQ_MODEL: str = "llama-3.3-70b-versatile"
    HUGGINGFACE_TOKEN: str = ""
    HUGGINGFACE_MODEL: str = "mistralai/Mixtral-8x7B-Instruct-v0.1"

# ---- Alertes -----------------------------------------------------
    # Vides = alertes desactivees, le systeme fonctionne normalement.
    ALERT_EMAIL_TO: str = ""
    ALERT_EMAIL_FROM: str = ""
    ALERT_SMTP_HOST: str = "smtp.gmail.com"
    ALERT_SMTP_PORT: int = 587
    ALERT_SMTP_USER: str = ""
    ALERT_SMTP_PASSWORD: str = ""
    # ---- CORS -------------------------------------------------------------
    CORS_ORIGINS: list[str] = Field(default_factory=lambda: ["http://localhost:3000"])

    # ---- Rate limiting ----------------------------------------------------
    RATE_LIMIT_PER_SECOND: int = 10
    RATE_LIMIT_BURST: int = 20

    # ---- BRVM business config --------------------------------------------
    BRVM_COURTAGE_PCT: float = 0.006  # 0.6%
    BRVM_TOB_PCT: float = 0.002  # 0.2%
    BRVM_SLIPPAGE_MIN_PCT: float = 0.005  # 0.5%

    # ---- Validators ------------------------------------------------------
    @field_validator("JWT_SECRET_KEY")
    @classmethod
    def jwt_secret_must_be_strong(cls, v: str) -> str:
        if v == "CHANGE_ME_IN_PRODUCTION":
            return v  # toléré en dev, check_production_config() bloque en prod
        if len(v) < 16:
            raise ValueError("JWT_SECRET_KEY doit faire au moins 16 caractères")
        return v

    @property
    def is_production(self) -> bool:
        return self.ENVIRONMENT == "production"

    def check_production_config(self) -> None:
        """À appeler au démarrage : refuse les valeurs par défaut en production."""
        if not self.is_production:
            return
        problems: list[str] = []
        if self.JWT_SECRET_KEY == "CHANGE_ME_IN_PRODUCTION":  # noqa: S105
            problems.append("JWT_SECRET_KEY est la valeur par défaut")
        if self.DEBUG:
            problems.append("DEBUG=True en production")
        if "changeme" in str(self.DATABASE_URL).lower():
            problems.append("DATABASE_URL contient encore le mot de passe par défaut")
        if "changeme" in str(self.REDIS_URL).lower():
            problems.append("REDIS_URL contient encore le mot de passe par défaut")
        if problems:
            raise RuntimeError(
                "Configuration production invalide :\n  - " + "\n  - ".join(problems)
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Singleton pour éviter de relire .env à chaque appel."""
    return Settings()
