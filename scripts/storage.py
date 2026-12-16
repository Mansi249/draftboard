"""Inspect local SeaweedFS or check access with one disposable object."""

import argparse
import os
import secrets
import time
from http.client import HTTPConnection
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError
from dotenv import dotenv_values

env = {**dotenv_values(Path(__file__).resolve().parents[1] / ".env"), **os.environ}
for name in ("S3_ACCESS_KEY", "S3_SECRET_KEY", "S3_BUCKET", "S3_PORT", "S3_REGION", "S3_PRESIGNED_URL_TTL"):
    if not env.get(name):
        raise SystemExit(f"Missing {name}. Check the project .env file.")
port = int(env["S3_PORT"])
bucket = env["S3_BUCKET"]
endpoint = f"http://127.0.0.1:{port}"
origins = ["http://localhost:5173", "http://127.0.0.1:5173"]


def client(secret=None):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name=env["S3_REGION"],
        aws_access_key_id=env["S3_ACCESS_KEY"],
        aws_secret_access_key=secret or env["S3_SECRET_KEY"],
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            proxies={},
            connect_timeout=3,
            read_timeout=10,
        ),
    )


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def init_cors(s3):
    rules = [{"AllowedOrigins": origins, "AllowedMethods": ["GET", "HEAD"]}]
    try:
        existing = s3.get_bucket_cors(Bucket=bucket)["CORSRules"]
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "NoSuchCORSConfiguration":
            raise
        s3.put_bucket_cors(Bucket=bucket, CORSConfiguration={"CORSRules": rules})
        print("Configured browser GET and HEAD for both Vite origins")
    else:
        require(existing == rules, "Different CORS rules already exist. Left unchanged.")
        print("Bucket CORS already configured")


def request(method, path, expected, origin=None):
    # No SDK credentials, cookies, redirects or proxy. Never print the signature.
    conn = HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        headers = {"Origin": origin} if origin else {}
        if method == "OPTIONS":
            headers["Access-Control-Request-Method"] = "GET"
        conn.request(method, path, headers=headers)
        response = conn.getresponse()
        require(response.status == expected, f"{method}: expected {expected}, got {response.status}")
        if method == "OPTIONS" and expected == 200:
            methods = response.getheader("Access-Control-Allow-Methods", "")
            require({m.strip() for m in methods.split(",")} == {"GET", "HEAD"}, "Check bucket CORS")
        return response.read(), response.getheader("Access-Control-Allow-Origin")
    finally:
        conn.close()


def check(s3, pause):
    key = f"_checks/{uuid4().hex}.txt"
    obj = {"Bucket": bucket, "Key": key}
    body = secrets.token_hex(32).encode("ascii")
    path = f"/{bucket}/{key}"
    print("Checking", key)
    result = s3.put_object(**obj, Body=body, ContentType="text/plain", IfNoneMatch="*")
    print("Signed PUT", result["ResponseMetadata"]["HTTPStatusCode"])
    try:
        data = s3.get_object(**obj)
        require(data["Body"].read() == body, "Signed download differed")
        print("Signed GET matched all", len(body), "bytes")

        request("GET", "/", 403)
        request("GET", f"/{bucket}?list-type=2", 403)
        request("GET", path, 403)
        request("PUT", path, 403)
        request("DELETE", path, 403)
        print("Anonymous list buckets, list objects, GET, PUT and DELETE: all 403")
        try:
            client(secrets.token_hex(32)).head_object(**obj)
        except ClientError as exc:
            require(exc.response["ResponseMetadata"]["HTTPStatusCode"] == 403, "Expected 403")
            print("Wrong signing secret: 403")
        else:
            raise RuntimeError("Wrong signing secret accepted")

        def signed_path(ttl):
            url = s3.generate_presigned_url("get_object", Params=obj, ExpiresIn=ttl)
            return url.removeprefix(endpoint)

        ttl = int(env["S3_PRESIGNED_URL_TTL"])
        signed = signed_path(ttl)
        for origin in origins:
            request("OPTIONS", path, 200, origin)
            downloaded, allowed = request("GET", signed, 200, origin)
            require(downloaded == body and allowed == origin, f"GET or CORS failed for {origin}")
        request("OPTIONS", path, 403, "https://unrelated.invalid")
        print(f"Presigned GET 200, {ttl}s TTL, bytes and both Vite origins verified")
        short = signed_path(2)
        request("GET", short, 200)
        time.sleep(3)
        request("GET", short, 403)
        print("Two-second presigned GET: 200 then 403 after expiry")
        if pause:
            input("Inspect or recreate the containers now. Press Enter after both are healthy. ")
            require(s3.get_object(**obj)["Body"].read() == body, "Stored bytes changed")
            request("GET", path, 403)
            print("Stored bytes and anonymous GET denial verified again")
    finally:
        deleted = s3.delete_object(**obj)
        print("Signed DELETE", deleted["ResponseMetadata"]["HTTPStatusCode"])

    try:
        s3.head_object(**obj)
    except ClientError as exc:
        require(exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404, "Expected 404")
        print("Signed HEAD after deletion: 404")
    else:
        raise RuntimeError("Test object still exists")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("init-cors")
    commands.add_parser("list")
    commands.add_parser("head").add_argument("key")
    commands.add_parser("check").add_argument("--pause", action="store_true")
    args = parser.parse_args()
    s3 = client()
    if args.action == "init-cors":
        init_cors(s3)
    elif args.action == "list":
        print(f"s3://{bucket}/")
        count = 0
        for page in s3.get_paginator("list_objects_v2").paginate(Bucket=bucket):
            for item in page.get("Contents", []):
                print(item["LastModified"], item["Size"], repr(item["Key"]))
                count += 1
        print(count, "objects")
    elif args.action == "head":
        info = s3.head_object(Bucket=bucket, Key=args.key)
        print(info["ContentType"], info["ContentLength"], "bytes", info["LastModified"])
    else:
        check(s3, args.pause)


if __name__ == "__main__":
    main()
