"""Keep file UUIDs stable and group them into version histories."""
from alembic import op
import sqlalchemy as sa

revision = "0003"
down_revision = "0002"


def upgrade():
    op.create_table("document_series",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("next_version", sa.Integer(), nullable=False, server_default="2"))
    op.add_column("documents", sa.Column("series_id", sa.UUID()))
    op.add_column("documents", sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"))
    op.execute("INSERT INTO document_series(id) SELECT id FROM documents")
    op.execute("UPDATE documents SET series_id = id")
    op.alter_column("documents", "series_id", nullable=False)
    op.create_foreign_key("fk_documents_series", "documents", "document_series", ["series_id"], ["id"])
    op.create_unique_constraint("uq_documents_version", "documents", ["series_id", "version_number"])
    op.create_check_constraint("ck_documents_version", "documents", "version_number > 0")
    op.add_column("annotations", sa.Column("resolved", sa.Boolean(), nullable=False, server_default="false"))
    op.create_table("annotation_replies",
        sa.Column("id", sa.UUID(), primary_key=True, server_default=sa.func.gen_random_uuid()),
        sa.Column("annotation_id", sa.UUID(), sa.ForeignKey("annotations.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("reviewer_id", sa.UUID(), nullable=False),
        sa.Column("comment", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.CheckConstraint("char_length(comment) <= 2000 AND comment ~ '[^[:space:]]'", name="ck_replies_comment"))
    op.create_index("ix_replies_thread", "annotation_replies", ["annotation_id", "created_at", "id"])


def downgrade():
    if op.get_bind().scalar(sa.text("""
        SELECT EXISTS(SELECT FROM document_series WHERE next_version > 2)
            OR EXISTS(SELECT FROM documents WHERE version_number <> 1 OR series_id <> id)
            OR EXISTS(SELECT FROM annotations WHERE resolved)
            OR EXISTS(SELECT FROM annotation_replies)
    """)):
        raise RuntimeError("Downgrade would discard version or discussion history")
    op.drop_table("annotation_replies")
    op.drop_column("annotations", "resolved")
    op.drop_column("documents", "version_number")
    op.drop_column("documents", "series_id")
    op.drop_table("document_series")
