"""Per-session model choice for the assistant.

Revision ID: 0012
Revises: 0011
Create Date: 2026-08-14

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("agent_sessions", sa.Column("model", sa.String(255), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_sessions", "model")
