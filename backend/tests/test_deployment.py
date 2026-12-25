"""Exercise the production boundary without connecting to a mail server or using real secrets."""
import secrets
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from redis.exceptions import ConnectionError

import auth
from config import Settings
from main import app
from verify_email import deliver


def production(**changes):
    values = dict(app_env="production", app_origin="https://review.example.org", cookie_secure=True,
                  postgres_password=secrets.token_hex(), redis_password=secrets.token_hex(),
                  s3_secret_key=secrets.token_hex())
    return Settings(**(values | changes))


@pytest.mark.parametrize("changes", [
    {"cookie_secure": False}, {"app_origin": None}, {"app_origin": "http://review.example.org"},
    {"app_origin": "https://localhost"}, {"app_origin": "https://review.example.org/path"},
    {"redis_password": "short"},
])
def test_production_rejects_local_defaults(changes):
    with pytest.raises(ValidationError):
        production(**changes)


def test_probe_isolation(monkeypatch, test_engine):
    assert production().download_ttl <= 60
    with TestClient(app) as client:
        assert client.get("/ready").status_code == 200
        def offline():
            raise ConnectionError("private")

        monkeypatch.setattr(auth.sessions, "ping", offline)
        failed = client.get("/ready")
        alive = client.get("/health")
        assert failed.status_code == 503 and "private" not in failed.text
        assert alive.status_code == 200
        assert failed.headers["x-request-id"] != alive.headers["x-request-id"]


def test_smtp_envelope(monkeypatch):
    for name in ("HOST", "USER", "PASSWORD", "FROM"):
        monkeypatch.setenv("SMTP_" + name, "test@example.org")
    with patch("verify_email.smtplib.SMTP_SSL") as connect:
        deliver("recipient@example.org", secrets.token_hex())
        client = connect.return_value.__enter__.return_value
        client.login.assert_called_once()
        assert connect.call_args.kwargs["context"].check_hostname
        assert client.send_message.call_args.kwargs["to_addrs"] == ["recipient@example.org"]
