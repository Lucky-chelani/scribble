"""Complete AI calling agent schema migration

Revision ID: 0001_ai_calling_agent
Revises: None
Create Date: 2026-12-19 22:15:00
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0001_ai_calling_agent"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    from app.database.migrate import sync_schema_on_connection

    bind = op.get_bind()
    sync_schema_on_connection(bind)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS leads CASCADE")
    op.execute("DROP TABLE IF EXISTS ticket_events CASCADE")
    op.execute("DROP TABLE IF EXISTS tool_calls CASCADE")
    op.execute("DROP TABLE IF EXISTS call_analysis CASCADE")
