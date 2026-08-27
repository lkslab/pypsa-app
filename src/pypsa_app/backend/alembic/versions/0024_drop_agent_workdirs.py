"""Drop the agent workdirs table and the session link to it.

The agent now works in the project directory, so its own workdir tree and the
agent_sessions.workdir_id link are gone.

Revision ID: 0024
Revises: 0023
Create Date: 2026-08-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("agent_sessions") as batch_op:
        batch_op.drop_constraint("fk_agent_sessions_workdir_id", type_="foreignkey")
        batch_op.drop_column("workdir_id")
    op.drop_index("ix_agent_workdirs_user_id", table_name="agent_workdirs")
    op.drop_table("agent_workdirs")


def downgrade() -> None:
    op.create_table(
        "agent_workdirs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("repo_url", sa.String(2048), nullable=False),
        sa.Column("ref", sa.String(255), nullable=True),
        sa.Column("base_commit", sa.String(40), nullable=False),
        sa.Column(
            "created_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_agent_workdirs_user_id", "agent_workdirs", ["user_id"])

    with op.batch_alter_table("agent_sessions") as batch_op:
        batch_op.add_column(sa.Column("workdir_id", sa.Uuid(), nullable=True))
        batch_op.create_foreign_key(
            "fk_agent_sessions_workdir_id",
            "agent_workdirs",
            ["workdir_id"],
            ["id"],
            ondelete="SET NULL",
        )
