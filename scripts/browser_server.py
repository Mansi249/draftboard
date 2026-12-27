"""Playwright's private API process. Only the parent test worker controls stdin."""

import base64
import http.client
import os
import select
import socketserver
import threading
import socket
import subprocess
import sys
import time
from contextlib import contextmanager, ExitStack
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

import pymupdf
from redis import Redis
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))
# This script runs outside the backend package. Resolve its imports from BACKEND first.
import database  # noqa: E402
import storage  # noqa: E402
from config import settings  # noqa: E402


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


@contextmanager
def pdf_worker(env):
    """Use the built Linux worker image with a unique DB, queue and bucket."""
    name, bucket = env["POSTGRES_DB"], env["S3_BUCKET"]
    assert name.startswith("review_test_") and bucket.startswith("review-test-")
    container = subprocess.check_output([
        "docker", "compose", "run", "--no-deps", "--rm", "-d",
        "-e", f"POSTGRES_DB={name}", "-e", f"S3_BUCKET={bucket}", "worker",
    ], cwd=BACKEND.parent, text=True).strip()
    try:
        with pymupdf.open() as pdf:
            for color in [(1, 0, 0), (0, 0, 1)]:
                page = pdf.new_page(width=400, height=240)
                page.draw_rect(page.rect, fill=color)
                page.insert_text((10, 24), f"Review page {pdf.page_count}")
            page = pdf.new_page(width=600, height=900)
            page.insert_text((140, 64), "Fine print", fontsize=12)
            for number in range(4, 101):
                page = pdf.new_page(width=400, height=600)
                page.insert_text((30, 50), f"Page {number}")
            yield base64.b64encode(pdf.tobytes()).decode("ascii")
    finally:
        # Capture only task lifecycle lines from this ephemeral worker.
        logs = subprocess.run(["docker", "logs", container], stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True).stdout
        for line in logs.splitlines():
            if ("Task review.thumbnail[" in line or "thumbnail document=" in line
                    or "Thumbnail ready document=" in line) and "://" not in line:
                print(line, file=sys.stderr)
        subprocess.run(["docker", "stop", container], check=True, stdout=subprocess.DEVNULL)
        # Kombu's two binding sets outlive disposable queues. Scope teardown to this run.
        queue = f"review.{name}.thumbnails"
        with Redis(host=settings.redis_host, port=settings.redis_port, db=1,
                   password=settings.redis_password.get_secret_value()) as broker:
            broker.delete(queue, "_kombu.binding." + queue, "_kombu.binding_permanent." + queue)


class RedisLink(socketserver.BaseRequestHandler):
    """Cut only this suite's Redis traffic. Never stop or reconfigure a shared broker."""
    def handle(self):
        if self.server.offline.is_set():
            return
        try:
            with socket.create_connection(("127.0.0.1", settings.redis_port), timeout=2) as upstream:
                peers = {self.request: upstream, upstream: self.request}
                while not self.server.offline.is_set():
                    for source in select.select(list(peers), [], [], 0.1)[0]:
                        data = source.recv(65536)
                        if not data:
                            return
                        peers[source].sendall(data)
        except OSError:
            return


@contextmanager
def serve(env, port=0):
    if not port:
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
    address = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:app", "--host", "127.0.0.1",
         "--port", str(port), "--log-level", "error"],
        cwd=BACKEND, env=env, stdin=subprocess.DEVNULL, stdout=sys.stderr,
    )
    try:
        deadline = time.monotonic() + 35
        while True:
            if proc.poll() is not None or time.monotonic() > deadline:
                raise RuntimeError("Isolated backend failed to start")
            try:
                with urlopen(address + "/health", timeout=0.4):
                    break
            except (URLError, OSError, http.client.HTTPException):
                time.sleep(0.1)
        yield address, port
    finally:
        proc.terminate()
        proc.wait(timeout=10)


if __name__ == "__main__":
    with resources() as env, socketserver.ThreadingTCPServer(("127.0.0.1", 0), RedisLink) as link:
        link.offline = threading.Event()
        link.daemon_threads = True
        threading.Thread(target=link.serve_forever, daemon=True).start()
        env["SESSION_REDIS_PORT"] = str(settings.redis_port)
        env["REDIS_PORT"] = str(link.server_address[1])
        with ExitStack() as stack:
            stack.callback(link.shutdown)
            second, _ = stack.enter_context(serve(env))
            port = 0
            while True:
                with serve(env, port) as (first, port):
                    print(first, second, flush=True)
                    for line in sys.stdin:
                        command_name = line.strip()
                        if command_name == "restart":
                            break
                        if command_name.startswith("mailbox "):
                            # Simulate private delivery entirely within the disposable suite.
                            import hashlib
                            from uuid import UUID
                            import auth
                            _, user, code = command_name.split()
                            assert database.engine.url.database.startswith("review_test_")
                            auth.sessions.set(auth.key("verify", str(UUID(user))),
                                              hashlib.sha256(code.encode()).hexdigest(), ex=900)
                            print("delivered", flush=True)
                        elif command_name == "pdf":
                            print(stack.enter_context(pdf_worker(env)), flush=True)
                        elif command_name == "offline":
                            link.offline.set()
                        elif command_name == "online":
                            link.offline.clear()
                    else:
                        break
