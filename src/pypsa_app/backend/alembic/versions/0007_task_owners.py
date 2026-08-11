"""Add task_owners table.

Revision ID: 0007
Revises: 0006
Create Date: 2026-08-03

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0007"
down_revision: str | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "task_owners",
        sa.Column("task_id", sa.String(155), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_task_owners_user_id", "task_owners", ["user_id"])
    op.create_index("ix_task_owners_created_at", "task_owners", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_task_owners_created_at", table_name="task_owners")
    op.drop_index("ix_task_owners_user_id", table_name="task_owners")
    op.drop_table("task_owners")
