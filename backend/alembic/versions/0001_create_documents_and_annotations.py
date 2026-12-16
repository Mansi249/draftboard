"""create documents and annotations

Revision ID: 0001
Create Date: 2026-12-16 13:53:10.543827

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '0001'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'documents',
        sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('original_filename', sa.String(length=255), nullable=False),
        sa.Column('object_key', sa.String(length=512), nullable=False),
        sa.Column('content_type', sa.String(length=100), nullable=False),
        sa.Column('size_bytes', sa.BigInteger(), nullable=False),
        sa.Column('width', sa.Integer(), nullable=False),
        sa.Column('height', sa.Integer(), nullable=False),
        sa.Column('status', sa.String(length=16), server_default='pending', nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("status IN ('pending', 'ready')", name='ck_documents_status'),
        sa.CheckConstraint('size_bytes > 0', name='ck_documents_size'),
        sa.CheckConstraint('width > 0 AND height > 0', name='ck_documents_dimensions'),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('object_key', name='uq_documents_object_key')
    )
    op.create_index('ix_documents_status_created_id', 'documents', ['status', 'created_at', 'id'], unique=False)

    op.create_table(
        'annotations',
        sa.Column('id', sa.Uuid(), server_default=sa.text('gen_random_uuid()'), nullable=False),
        sa.Column('document_id', sa.Uuid(), nullable=False),
        sa.Column('x', sa.Double(), nullable=False),
        sa.Column('y', sa.Double(), nullable=False),
        sa.Column('width', sa.Double(), nullable=False),
        sa.Column('height', sa.Double(), nullable=False),
        sa.Column('comment', sa.Text(), nullable=False),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
        sa.CheckConstraint("char_length(comment) <= 2000 AND comment ~ '[^[:space:]]'", name='ck_annotations_comment'),
        sa.CheckConstraint('width > 0 AND width <= 1 AND height > 0 AND height <= 1', name='ck_annotations_dimensions'),
        sa.CheckConstraint('x + width <= 1 AND y + height <= 1', name='ck_annotations_bounds'),
        sa.CheckConstraint('x >= 0 AND x < 1 AND y >= 0 AND y < 1', name='ck_annotations_origin'),
        sa.ForeignKeyConstraint(['document_id'], ['documents.id'], name='fk_annotations_document', ondelete='CASCADE'),
        sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_annotations_document_created_id', 'annotations', ['document_id', 'created_at', 'id'], unique=False)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_annotations_document_created_id', table_name='annotations')
    op.drop_table('annotations')
    op.drop_index('ix_documents_status_created_id', table_name='documents')
    op.drop_table('documents')
