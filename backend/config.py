from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import URL


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[1] / ".env",
        extra="ignore",  # The root file also configures SeaweedFS.
        hide_input_in_errors=True,
    )

    postgres_host: str = "127.0.0.1"
    postgres_port: int = Field(ge=1, le=65535)
    postgres_db: str = Field(min_length=1)
    postgres_user: str = Field(min_length=1)
    postgres_password: SecretStr = Field(min_length=1)

    s3_bucket: str = Field(min_length=1)
    s3_access_key: SecretStr = Field(min_length=1)
    s3_secret_key: SecretStr = Field(min_length=1)
    s3_port: int = Field(ge=1, le=65535)
    s3_region: str = Field(min_length=1)
    s3_presigned_url_ttl: int = Field(gt=0, le=604800)
    max_upload_bytes: int = Field(default=10 * 1024 * 1024, gt=0)
    max_image_pixels: int = Field(default=25_000_000, gt=0)
    upload_grace_seconds: int = Field(default=3600, gt=0)

    @property
    def max_request_bytes(self) -> int:
        return self.max_upload_bytes + 64 * 1024

    @property
    def database_url(self) -> URL:
        return URL.create(
            "postgresql+psycopg",
            username=self.postgres_user,
            password=self.postgres_password.get_secret_value(),
            host=self.postgres_host,
            port=self.postgres_port,
            database=self.postgres_db,
        )


settings = Settings()
