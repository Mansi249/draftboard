"""Authenticated ownership, sharing and correction references."""
from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"


def upgrade():
    op.execute("""CREATE TABLE users (
        id uuid PRIMARY KEY DEFAULT gen_random_uuid(), email varchar(254) UNIQUE NOT NULL,
        name varchar(60) NOT NULL, password_hash text NOT NULL)""")
    op.execute("ALTER TABLE document_series ADD owner_id uuid REFERENCES users(id)")
    op.create_index("ix_document_series_owner_id", "document_series", ["owner_id"])
    op.execute("""CREATE TABLE document_grants (
        series_id uuid REFERENCES document_series(id) ON DELETE CASCADE,
        user_id uuid REFERENCES users(id), role varchar(10) NOT NULL,
        PRIMARY KEY(series_id,user_id),
        CONSTRAINT ck_grants_role CHECK(role IN ('editor','reviewer','viewer')))""")
    op.create_index("ix_document_grants_user_id", "document_grants", ["user_id"])
    op.execute("ALTER TABLE documents ADD revision_notes varchar(2000)")
    op.execute("""ALTER TABLE annotations ADD author_id uuid REFERENCES users(id),
        ADD awaiting_review boolean NOT NULL DEFAULT false,
        ADD CONSTRAINT ck_review_state CHECK(NOT (resolved AND awaiting_review))""")
    op.execute("""ALTER TABLE annotation_replies ALTER reviewer_id DROP NOT NULL,
        ADD author_id uuid REFERENCES users(id), ADD reference_id uuid REFERENCES documents(id),
        ADD reference_page integer,
        ADD CONSTRAINT ck_reply_identity CHECK((author_id IS NULL) <> (reviewer_id IS NULL)),
        ADD CONSTRAINT ck_reply_reference CHECK((reference_id IS NULL) = (reference_page IS NULL)
            AND reference_page > 0)""")


def downgrade():
    if op.get_bind().scalar(sa.text("""
        SELECT EXISTS(SELECT FROM users) OR EXISTS(SELECT FROM documents WHERE revision_notes IS NOT NULL)
        OR EXISTS(SELECT FROM annotations WHERE awaiting_review)
        OR EXISTS(SELECT FROM annotation_replies WHERE reference_id IS NOT NULL)
    """)):
        raise RuntimeError("Downgrade would discard accounts or review data")
    op.execute("""ALTER TABLE annotation_replies DROP author_id, DROP reference_page,
        DROP reference_id, ALTER reviewer_id SET NOT NULL""")
    op.execute("ALTER TABLE annotations DROP author_id, DROP awaiting_review")
    op.drop_column("documents", "revision_notes")
    op.drop_table("document_grants")
    op.drop_column("document_series", "owner_id")
    op.drop_table("users")
