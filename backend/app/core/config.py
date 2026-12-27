from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = Field(default="development")
    log_level: str = Field(default="INFO")
    eval_endpoints_enabled: bool = Field(default=False)
    ndr_poller_enabled: bool = Field(default=True)
    ndr_poll_interval_seconds: int = Field(default=20, ge=5)

    reminder_worker_enabled: bool = Field(default=True)
    reminder_after_seconds: int = Field(default=1800, ge=1)
    reminder_poll_interval_seconds: int = Field(default=30, ge=1)

    database_url: str = Field(
        default="postgresql+asyncpg://dellivery:dellivery@localhost:5432/dellivery_ndr"
    )

    tms_base_url: str = Field(default="https://d2fx6o52qv8n2b.cloudfront.net")
    tms_api_key: str = Field(default="")
    tms_rate_limit_per_minute: int = Field(default=25, ge=1, le=30)
    tms_request_timeout_seconds: float = Field(default=15.0, gt=0)
    tms_max_retries: int = Field(default=5, ge=1)

    tms_gateway_mode: Literal["python", "rust"] = Field(default="python")
    tms_gateway_url: str = Field(default="http://localhost:8080")
    gateway_shared_secret: str = Field(default="")
    tms_gateway_connect_timeout_seconds: float = Field(default=1.5, gt=0)
    tms_gateway_read_timeout_seconds: float = Field(default=30.0, gt=0)
    tms_gateway_write_timeout_seconds: float = Field(default=20.0, gt=0)

    llm_provider: Literal["gemini", "fallback"] = Field(default="gemini")
    gemini_api_key: str = Field(default="")
    gemini_model: str = Field(default="gemini-2.5-flash")

    pii_hash_salt: str = Field(default="dev-only-change-in-production")
    estimated_rto_cost_inr: float = Field(default=175.0, ge=0)
    cors_origins: str = Field(default="http://localhost:3000,http://127.0.0.1:3000")
    ops_api_key: str = Field(default="")

    outbox_worker_enabled: bool = Field(default=True)
    outbox_poll_interval_seconds: int = Field(default=10, ge=1)
    outbox_inflight_stale_seconds: int = Field(default=60, ge=5)
    tms_webhook_enabled: bool = Field(default=True)
    tms_webhook_secret: str = Field(default="")
    ndr_auto_outreach_enabled: bool = Field(default=False)
    public_rate_limit_per_minute: int = Field(default=60, ge=1)

    def validate_production_safety(self) -> None:
        if self.tms_gateway_mode == "rust" and not self.tms_gateway_url.strip():
            raise RuntimeError("TMS_GATEWAY_URL must be set when TMS_GATEWAY_MODE=rust")
        if self.app_env.lower() == "production":
            if self.eval_endpoints_enabled:
                raise RuntimeError("EVAL_ENDPOINTS_ENABLED must be false in production")
            if not self.ops_api_key:
                raise RuntimeError("OPS_API_KEY must be set in production")
            if self.pii_hash_salt == "dev-only-change-in-production":
                raise RuntimeError("PII_HASH_SALT must be changed from default in production")
            if "*" in self.cors_origins:
                raise RuntimeError("CORS_ORIGINS cannot contain wildcard '*' in production")
            if self.tms_gateway_mode == "rust":
                secret = self.gateway_shared_secret.strip()
                if len(secret) < 16 or "dev-only" in secret or secret == "changeme":
                    raise RuntimeError(
                        "GATEWAY_SHARED_SECRET must be a >=16-char secret in production when TMS_GATEWAY_MODE=rust"
                    )


@lru_cache
def get_settings() -> Settings:
    return Settings()
