"""Resolve host and worker settings from the environment and the project-root .env file."""

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    """Validate shared configuration at startup, before any request can use it."""
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        extra="ignore",  # The root file also configures SeaweedFS.
        hide_input_in_errors=True,
    )

    app_env: Literal["development", "test", "production"] = "development"
    app_origin: str | None = None
    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(ge=1, le=65535)
    postgres_db: str = Field(min_length=1)
    postgres_user: str = Field(min_length=1)
    postgres_password: SecretStr = Field(min_length=1)

    # Only a directly connected, explicitly trusted proxy may supply X-Real-IP.
    trusted_proxy_ip: str = ""
    uploads_per_minute: int = Field(default=30, ge=1)
    revisions_per_minute: int = Field(default=20, ge=1)
    annotations_per_minute: int = Field(default=120, ge=1)
    replies_per_minute: int = Field(default=120, ge=1)
    storage_quota_bytes: int = Field(default=1073741824, ge=1)

    redis_host: str = "127.0.0.1"
    redis_port: int = Field(default=16379, ge=1, le=65535)
    # The browser harness can interrupt Pub/Sub through a proxy while keeping sessions reachable.
    session_redis_port: int | None = None
    session_seconds: int = Field(default=28800, ge=1)
    cookie_secure: bool = False
    redis_password: SecretStr = Field(min_length=1)

    s3_bucket: str = Field(min_length=1)
    s3_access_key: SecretStr = Field(min_length=1)
    s3_secret_key: SecretStr = Field(min_length=1)
    s3_host: str = "127.0.0.1"
    s3_port: int = Field(ge=1, le=65535)
    s3_region: str = Field(min_length=1)
    s3_presigned_url_ttl: int = Field(gt=0, le=604800)
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    max_image_pixels: int = Field(default=25_000_000, gt=0)
    upload_grace_seconds: int = Field(default=3600, gt=0)

    @model_validator(mode="after")
    def check_boundary(self):
        """The browser origin is trusted configuration, never derived from a request Host."""
        origin = urlsplit(self.app_origin or "")
        if self.app_origin and (not origin.hostname or origin.scheme not in ("http", "https")
                or origin.username is not None or origin.path or origin.query or origin.fragment
                or origin.geturl() != self.app_origin or origin.port == 0):
            raise ValueError("Set APP_ORIGIN to a single origin without a trailing slash")
        if self.app_env == "production":
            if not self.cookie_secure or origin.scheme != "https" or origin.hostname in ("localhost", "127.0.0.1", "::1"):
                raise ValueError("Production requires an HTTPS origin and secure cookies")
            secrets = {s.get_secret_value() for s in (self.postgres_password, self.redis_password, self.s3_secret_key)}
            if len(secrets) != 3 or any(len(s) < 32 for s in secrets):
                raise ValueError("Supply three independent secrets of at least 32 characters")
        return self

    @property
    def download_ttl(self) -> int:
        # SeaweedFS cannot revoke individual signatures after an ACL change.
        return min(self.s3_presigned_url_ttl, 60)

    @property
    def max_request_bytes(self) -> int:
        # Multipart boundaries and field headers consume space beyond the file itself.
        return self.max_upload_bytes + 64 * 1024

    @property
    def database_url(self) -> URL:
        # Pass credentials as separate fields so URL punctuation in a password stays literal.
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


settings = Settings()
