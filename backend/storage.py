from functools import lru_cache
from hashlib import sha256

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from config import settings

STORAGE_ERRORS = (BotoCoreError, ClientError)


@lru_cache
def s3_client():
    # The API and browser both reach this loopback address on the host.
    return boto3.session.Session().client(
        "s3",
        endpoint_url=f"http://127.0.0.1:{settings.s3_port}",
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
    scope = f"review-v1/{identity}/{settings.s3_bucket}/{key}"
    return sha256(scope.encode()).hexdigest()


def put_image(key: str, data: bytes, content_type: str, owner: str) -> str:
    result = s3_client().put_object(
        Bucket=settings.s3_bucket, Key=key, Body=data,
        ContentType=content_type, IfNoneMatch="*",
        Metadata={"review-owner": owner, "review-sha256": sha256(data).hexdigest()},
    )
    return result["ETag"]


def delete_image(key: str, etag: str, owner: str) -> bool:
    obj = {"Bucket": settings.s3_bucket, "Key": key}
    current = s3_client().head_object(**obj)
    if current["ETag"] != etag or current["Metadata"].get("review-owner") != owner:
        return False
    s3_client().delete_object(**obj, IfMatch=etag)
    return True


def image_url(key: str) -> str:
    return s3_client().generate_presigned_url(
        "get_object",
        Params={"Bucket": settings.s3_bucket, "Key": key},
        ExpiresIn=settings.s3_presigned_url_ttl,
    )
