"""Local operator only. Never reassign an owned series."""
import argparse
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

import database
from models import DocumentSeries, User


def assign(email: str, apply: bool):
    """Preview or claim all unowned series. Keep the null-owner predicate in the update itself."""
    with Session(database.engine) as db:
        user = db.scalar(select(User).where(User.email == email.strip().lower()))
        if not user:
            raise ValueError("Register the selected email first")
        if not user.email_verified:
            raise ValueError("Verify this account's email before assigning documents")
        unowned = DocumentSeries.owner_id.is_(None)
        if not apply:
            return db.scalar(select(func.count()).select_from(DocumentSeries).where(unowned))
        count = db.execute(update(DocumentSeries).where(unowned).values(owner_id=user.id)).rowcount
        db.commit()
        return count


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--email", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        print("Assigned" if args.apply else "Would assign", assign(args.email, args.apply), "unowned series")
    except ValueError as error:
        parser.error(str(error))
