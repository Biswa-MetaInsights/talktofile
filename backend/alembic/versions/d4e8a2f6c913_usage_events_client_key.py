"""usage_events: client_key + is_guest for per-network daily caps

Revision ID: d4e8a2f6c913
Revises: b8d3f1a95c27
Create Date: 2026-12-11 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = 'd4e8a2f6c913'
down_revision: Union[str, None] = 'b8d3f1a95c27'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table('usage_events') as batch:
        batch.add_column(sa.Column('client_key', sa.String(length=32), nullable=False, server_default=''))
        batch.add_column(sa.Column('is_guest', sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_index(op.f('ix_usage_events_client_key'), 'usage_events', ['client_key'], unique=False)


def downgrade() -> None:
    op.drop_index(op.f('ix_usage_events_client_key'), table_name='usage_events')
    with op.batch_alter_table('usage_events') as batch:
        batch.drop_column('is_guest')
        batch.drop_column('client_key')
