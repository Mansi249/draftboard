"""Use the application engine for migrations so an isolated test engine also redirects Alembic."""

import logging

from alembic import context

from database import engine
from models import Base

logging.basicConfig(level=logging.WARNING)
logging.getLogger("alembic").setLevel(logging.INFO)


# Importing the mapped classes registers their tables on Base.metadata. The revision
# scripts still control data backfills that a metadata comparison cannot infer.
def run_migrations() -> None:
    if context.is_offline_mode():
        context.configure(url=engine.url, target_metadata=Base.metadata, literal_binds=True)
        with context.begin_transaction():
            context.run_migrations()
    else:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=Base.metadata)
            with context.begin_transaction():
                # Serialize even two simultaneous release commands before reading alembic_version.
                # PostgreSQL releases this database-local lock at commit or rollback.
                connection.exec_driver_sql("SELECT pg_advisory_xact_lock(728148, 1)")
                context.run_migrations()


run_migrations()
