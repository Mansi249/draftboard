"""Page-aware documents and independent thumbnail state."""
from alembic import op
import sqlalchemy as sa

revision = "0002"
down_revision = "0001"


def upgrade():
    op.add_column("documents", sa.Column("page_count", sa.Integer(), nullable=False, server_default="1"))
    op.add_column("documents", sa.Column("thumbnail_status", sa.String(16), nullable=False, server_default="none"))
    op.add_column("documents", sa.Column("thumbnail_started_at", sa.DateTime(timezone=True)))
    op.add_column("annotations", sa.Column("page", sa.Integer(), nullable=False, server_default="1"))
    op.create_check_constraint("ck_documents_pages", "documents",
                               "page_count >= 1 AND (content_type = 'application/pdf' OR page_count = 1)")
    op.create_check_constraint("ck_documents_thumbnail", "documents",
                               "thumbnail_status IN ('none','pending','processing','ready','failed')")
    op.create_check_constraint("ck_annotations_page", "annotations", "page >= 1")
    op.create_index("ix_annotations_page", "annotations", ["document_id", "page", "created_at", "id"])


def downgrade():
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS(SELECT 1 FROM documents WHERE content_type = 'application/pdf')"
    )):
        raise RuntimeError("Downgrade would discard PDF page and thumbnail metadata")
    op.drop_index("ix_annotations_page", table_name="annotations")
    op.drop_constraint("ck_annotations_page", "annotations", type_="check")
    op.drop_constraint("ck_documents_thumbnail", "documents", type_="check")
    op.drop_constraint("ck_documents_pages", "documents", type_="check")
    op.drop_column("annotations", "page")
    op.drop_column("documents", "thumbnail_started_at")
    op.drop_column("documents", "thumbnail_status")
    op.drop_column("documents", "page_count")
