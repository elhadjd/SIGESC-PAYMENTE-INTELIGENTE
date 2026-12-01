"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for ZPI. All secrets come from the environment."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "ZYVO Payment Intelligence"
    app_env: str = "development"
    debug: bool = False
    api_prefix: str = "/api/v1"
    secret_key: str = Field(default="change-me-in-production-use-long-random-string")
    bootstrap_admin_token: str = Field(
        default="",
        description="One-time token required to create the first admin user",
    )

    # Database
    database_url: str = Field(
        default="mysql+pymysql://zpi:zpi@127.0.0.1:3307/zpi?charset=utf8mb4",
    )

    # Redis / queue
    redis_url: str = Field(default="redis://127.0.0.1:6380/0")
    queue_name: str = "zpi:document_jobs"
    job_max_retries: int = 3
    job_retry_backoff_seconds: int = 30
    job_visibility_timeout_seconds: int = 300
    # Sprint A2.5.2 — heartbeat interval must be < visibility timeout
    job_lease_heartbeat_seconds: float = 60.0
    # Sprint A2.5.3 — periodic recover + MySQL→Redis reconciliation
    job_recover_interval_seconds: float = 30.0
    job_reconcile_interval_seconds: float = 60.0
    job_reconcile_batch_size: int = 50
    job_reconcile_lock_seconds: int = 55
    # Sprint A2.3 — transactional outbox dispatcher
    outbox_batch_size: int = 20
    outbox_lease_seconds: int = 30
    outbox_max_attempts: int = 20
    outbox_poll_interval_seconds: float = 1.0
    outbox_backoff_base_seconds: int = 2
    outbox_backoff_max_seconds: int = 300

    # Auth
    access_token_expire_minutes: int = 60
    jwt_algorithm: str = "HS256"
    api_key_prefix: str = "zpi"

    # Storage
    storage_root: Path = Field(default=Path("/var/lib/zpi/storage"))
    max_upload_bytes: int = 15 * 1024 * 1024  # 15 MB
    max_pdf_pages: int = 20
    # Sprint A2.2 — orphan reconciliation grace (seconds); default 1 hour
    storage_reconcile_grace_seconds: int = 3600
    storage_reconcile_lock_timeout_seconds: int = 300
    allowed_extensions: set[str] = Field(
        default_factory=lambda: {".pdf", ".jpg", ".jpeg", ".png", ".webp"}
    )
    allowed_mime_types: set[str] = Field(
        default_factory=lambda: {
            "application/pdf",
            "image/jpeg",
            "image/png",
            "image/webp",
        }
    )

    # OCR
    ocr_engine: str = "tesseract"  # tesseract | paddle (paddle optional)
    tesseract_cmd: str | None = None
    ocr_languages: str = "por+eng"

    # Rate limiting
    rate_limit_per_minute: int = 120
    upload_rate_limit_per_minute: int = 30

    # CORS — store as comma-separated string for reliable env parsing
    cors_origins: str = Field(
        default="http://localhost:5173,http://127.0.0.1:5173"
    )

    # Ports (documented; actual binding via compose)
    api_port: int = 8100

    @property
    def cors_origin_list(self) -> list[str]:
        raw = self.cors_origins.strip()
        if raw.startswith("["):
            import json

            data = json.loads(raw)
            return [str(item) for item in data]
        return [item.strip() for item in raw.split(",") if item.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.lower() == "production"


@lru_cache
def get_settings() -> Settings:
    return Settings()
