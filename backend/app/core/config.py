"""Application settings, loaded once from environment variables / .env.

Secrets (encryption and HMAC keys) are never hard-coded. For local development run
``python scripts/init_env.py`` once to generate a ``.env`` with fresh random keys.
"""

from __future__ import annotations

import base64
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]


def _decode_key(value: str, name: str) -> bytes:
    try:
        raw = base64.urlsafe_b64decode(value.encode())
    except Exception as exc:  # pragma: no cover - defensive
        raise ValueError(f"{name} must be url-safe base64") from exc
    if len(raw) != 32:
        raise ValueError(f"{name} must decode to exactly 32 bytes")
    return raw


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="NIRNAY_",
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    env: Literal["dev", "test", "prod"] = "dev"
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'nirnay.db').as_posix()}"
    vault_database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'aadhaar_vault.db').as_posix()}"

    # 32-byte keys, url-safe base64. Separate keys limit the blast radius of a leak.
    data_key: str = Field(..., description="AES-256-GCM key for PAN / mobile")
    hmac_key: str = Field(..., description="HMAC-SHA256 key for blind indexes")
    vault_key: str = Field(..., description="AES-256-GCM key for the Aadhaar vault")
    blob_key: str = Field(..., description="Master key that wraps per-document data keys")

    # dev auth reads identity from headers; replaced by real auth in the auth feature
    auth_mode: Literal["dev"] = "dev"
    cors_origins: list[str] = ["http://localhost:5174", "http://127.0.0.1:5174"]

    # background jobs
    run_background_jobs: bool = True
    outbox_poll_seconds: float = 1.0
    draft_expiry_days: int = 30
    expiry_sweep_seconds: float = 3600.0
    idempotency_ttl_hours: int = 24

    # documents (Feature 2)
    blob_dir: str = (BACKEND_DIR / "data" / "blobs").as_posix()
    max_upload_mb: int = 15
    max_pdf_pages: int = 50
    max_image_megapixels: int = 40
    ocr_threads: int = 4            # measured best on a 12-core hybrid CPU (docs/02 §4.6)
    ocr_max_side_px: int = 1600     # larger images are downscaled first: faster, same accuracy
    worker_poll_seconds: float = 0.5
    job_lease_seconds: int = 120
    job_max_attempts: int = 3
    non_loan_retention_days: int = 180  # documents of withdrawn / expired applications

    # data connectors (Feature 4)
    aa_notification_secret: str = "dev-aa-shared-secret-change-me"
    aa_purpose_code: str = "105"   # confirm against api.rebit.org.in/purpose before go-live (docs/04 §2)
    bureau_reuse_days: int = 30
    market_seed_per_locality: int = 400  # synthetic registered sales per locality (valuation simulator)
    stp_enabled: bool = True  # Feature 10: straight-through approval of clean low-risk cases (kill-switch)
    sla_working_days: int = 5  # Feature 11: decision target from submission
    auto_assign: bool = True  # Feature 11: least-loaded allocation of new work
    monitoring_interval_seconds: int = 900  # Feature 15: monitoring cycle
    saathi_llm_enabled: bool = False  # Feature 17: optional Claude fallback for unrecognised questions (needs the anthropic SDK + credentials)
    credit_info_retention_days: int = 183  # RBI: ≤ 6 months

    @field_validator("data_key", "hmac_key", "vault_key", "blob_key")
    @classmethod
    def _check_key(cls, v: str, info) -> str:
        _decode_key(v, info.field_name)
        return v

    @property
    def data_key_bytes(self) -> bytes:
        return _decode_key(self.data_key, "data_key")

    @property
    def hmac_key_bytes(self) -> bytes:
        return _decode_key(self.hmac_key, "hmac_key")

    @property
    def vault_key_bytes(self) -> bytes:
        return _decode_key(self.vault_key, "vault_key")

    @property
    def blob_key_bytes(self) -> bytes:
        return _decode_key(self.blob_key, "blob_key")


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
