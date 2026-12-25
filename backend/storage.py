"""Keep private S3 object operations and short-lived browser access in one place."""

from functools import lru_cache
from hashlib import sha256

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from config import settings

STORAGE_ERRORS = (BotoCoreError, ClientError)


@lru_cache
def s3_client():
    """Reuse the connection pool within a process and leave retry decisions to the caller."""
    # The host API signs browser URLs. The worker uses the Compose hostname.
    return boto3.session.Session().client(
        "s3",
        endpoint_url=f"http://{settings.s3_host}:{settings.s3_port}",
        region_name=settings.s3_region,
        aws_access_key_id=settings.s3_access_key.get_secret_value(),
        aws_secret_access_key=settings.s3_secret_key.get_secret_value(),
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            proxies={},
            connect_timeout=3,
            read_timeout=15,
            retries={"total_max_attempts": 1},
        ),
    )


def owner_tag(identity: str, key: str) -> str:
    """Bind cleanup metadata to this database, bucket and key. This marker is not a secret."""
    scope = f"review-v1/{identity}/{settings.s3_bucket}/{key}"
    return sha256(scope.encode()).hexdigest()


def put_image(key: str, data: bytes, content_type: str, owner: str) -> str:
    """Create an original conditionally so a key collision cannot overwrite a stored file."""
    result = s3_client().put_object(
        Bucket=settings.s3_bucket, Key=key, Body=data,
        ContentType=content_type, IfNoneMatch="*",
        Metadata={"review-owner": owner, "review-sha256": sha256(data).hexdigest()},
    )
    return result["ETag"]


def delete_image(key: str, etag: str, owner: str) -> bool:
    """Check ownership, then condition deletion on the observed ETag to detect a changed object."""
    obj = {"Bucket": settings.s3_bucket, "Key": key}
    current = s3_client().head_object(**obj)
    if current["ETag"] != etag or current["Metadata"].get("review-owner") != owner:
        return False
    s3_client().delete_object(**obj, IfMatch=etag)
    return True


def image_url(key: str) -> str:
    """Sign locally after authorization. Signing alone cannot confirm that the object exists."""
    signed = s3_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.s3_bucket, "Key": key},
        ExpiresIn=settings.download_ttl,
    )
    if settings.app_origin:
        # Nginx restores the internal Host and strips /objects before signature validation.
        from urllib.parse import urlsplit
        parts = urlsplit(signed)
        return f"{settings.app_origin}/objects{parts.path}?{parts.query}"
    return signed
