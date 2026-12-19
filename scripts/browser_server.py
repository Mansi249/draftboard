"""Playwright's private API process. Only the parent test worker controls stdin."""

import os
import socket
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
import database
import storage
from config import settings


@contextmanager
def resources():
    name = "review_test_" + uuid4().hex
    bucket = "review-test-" + uuid4().hex
    s3 = storage.s3_client()
    admin = create_engine(settings.database_url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    database.engine = create_engine(settings.database_url.set(database=name))
    with admin.connect() as connection:
        connection.exec_driver_sql(f'CREATE DATABASE "{name}"')
        try:
            command.upgrade(Config(str(BACKEND / "alembic.ini")), "head")
            s3.create_bucket(Bucket=bucket)
            try:
                s3.put_bucket_cors(Bucket=bucket, CORSConfiguration={"CORSRules": [{
                    "AllowedOrigins": ["http://127.0.0.1:5173"], "AllowedMethods": ["GET", "HEAD"]
                }]})
                yield dict(os.environ, POSTGRES_DB=name, S3_BUCKET=bucket, S3_PRESIGNED_URL_TTL="3")
            finally:
                for obj in s3.list_objects_v2(Bucket=bucket).get("Contents", []):
                    s3.delete_object(Bucket=bucket, Key=obj["Key"])
                s3.delete_bucket(Bucket=bucket)
        finally:
            database.engine.dispose()
            connection.exec_driver_sql(f'DROP DATABASE "{name}"')


def serve(env):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    while True:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1",
             "--port", str(port), "--log-level", "error"],
            cwd=BACKEND, env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr,
        )
        try:
            deadline = time.monotonic() + 25
            while True:
                if proc.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("Isolated backend failed to start")
                try:
                    with urlopen(address + "/health", timeout=0.4):
                        break
                except (URLError, TimeoutError):
                    time.sleep(0.1)
            print(address, flush=True)
            if sys.stdin.readline().strip() != "restart":
                return
        finally:
            proc.terminate()
            proc.wait(timeout=10)


if __name__ == "__main__":
    with resources() as test_env:
        serve(test_env)
