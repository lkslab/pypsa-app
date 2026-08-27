"""Link runs back to the agent session that created them.

Adds agent_session_id (SET NULL on session delete) and agent_resumed, the
cross-process marker the sync loop uses to fire a resume turn exactly once.

Revision ID: 0015
Revises: 0014
Create Date: 2026-08-19

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0015"
down_revision: str | None = "0014"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("runs") as batch_op:
        batch_op.add_column(sa.Column("agent_session_id", sa.Uuid(), nullable=True))
        batch_op.add_column(
            sa.Column(
                "agent_resumed",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            )
        )
        batch_op.create_foreign_key(
            "fk_runs_agent_session_id",
            "agent_sessions",
            ["agent_session_id"],
            ["id"],
            ondelete="SET NULL",
        )
    op.create_index("ix_runs_agent_session_id", "runs", ["agent_session_id"])


def downgrade() -> None:
    op.drop_index("ix_runs_agent_session_id", table_name="runs")
    with op.batch_alter_table("runs") as batch_op:
        batch_op.drop_constraint("fk_runs_agent_session_id", type_="foreignkey")
        batch_op.drop_column("agent_resumed")
        batch_op.drop_column("agent_session_id")
