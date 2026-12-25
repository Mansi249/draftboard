"""Operator delivery to the registered mailbox via production SMTP or the local Windows clipboard."""
import argparse
from email.message import EmailMessage
import os
import smtplib
import ssl
import subprocess

from sqlalchemy import select
from sqlalchemy.orm import Session

import database
from config import settings
from auth import issue_challenge
from models import User


def deliver(address: str, code: str):
    """Use implicit TLS and the account address only. Never fall back to clipboard on failure."""
    message = EmailMessage()
    message["From"] = os.environ["SMTP_FROM"]
    message["To"] = address
    message["Subject"] = "DraftBoard email verification"
    message.set_content(f"Your one-use verification code expires in 15 minutes.\n\n{code}")
    with smtplib.SMTP_SSL(os.environ["SMTP_HOST"], int(os.getenv("SMTP_PORT", "465")),
                          context=ssl.create_default_context(), timeout=10) as client:
        client.login(os.environ["SMTP_USER"], os.environ["SMTP_PASSWORD"])
        client.send_message(message, to_addrs=[address])


def main():
    """Hand off a short-lived code to a trusted operator for delivery to the registered address."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    args = parser.parse_args()
    with Session(database.engine) as db:
        account = db.execute(select(User.id, User.email).where(
            User.email == args.email.strip().lower(), User.email_verified.is_(False))).first()
    if not account:
        parser.error("No unverified account at this address")
    code = issue_challenge(account.id)
    if settings.app_env == "production":
        try:
            deliver(account.email, code)
        except (OSError, KeyError, ValueError, smtplib.SMTPException):
            parser.exit(1, "Delivery unconfirmed. Check SMTP configuration and issue a fresh code.\n")
        print("Verification message accepted by SMTP.")
        return
    subprocess.run(["clip.exe"], input=code.encode("ascii"), check=True)
    print("One-use code copied for 15 minutes. Send privately to that exact mailbox and clear the clipboard.")


if __name__ == "__main__":
    main()
