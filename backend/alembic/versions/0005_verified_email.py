"""Require independent evidence for email-based access."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"


def upgrade():
    op.add_column("documents", sa.Column("uploaded_by", sa.UUID(), sa.ForeignKey("users.id")))
    op.add_column("users", sa.Column("email_verified", sa.Boolean(), nullable=False, server_default="false"))


def downgrade():
    if op.get_bind().scalar(sa.text("""
        SELECT EXISTS(SELECT FROM users WHERE email_verified)
            OR EXISTS(SELECT FROM documents WHERE uploaded_by IS NOT NULL)
    """)):
        raise RuntimeError("Downgrade would discard verification or upload attribution")
    op.drop_column("documents", "uploaded_by")
    op.drop_column("users", "email_verified")
