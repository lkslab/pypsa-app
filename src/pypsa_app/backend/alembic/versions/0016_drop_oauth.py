"""Drop OAuth support.

Removes the user_oauth_providers table and prunes the OAuth-only users (role
user or pending). Owned resources cascade via their user_id foreign keys. Admins,
bot service accounts, and the system and demo users are kept.

Revision ID: 0016
Revises: 0015
Create Date: 2026-08-19

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0016"
down_revision: str | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index(
        op.f("ix_user_oauth_providers_user_id"), table_name="user_oauth_providers"
    )
    op.drop_table("user_oauth_providers")
    op.execute(
        "DELETE FROM users "
        "WHERE role NOT IN ('admin', 'bot') AND username NOT IN ('system', 'demo')"
    )


def downgrade() -> None:
    op.create_table(
        "user_oauth_providers",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(50), nullable=False),
        sa.Column("provider_id", sa.String(255), nullable=False),
        sa.Column(
            "created_at",
            sa.TIMESTAMP(),
            server_default=sa.text("(CURRENT_TIMESTAMP)"),
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("provider", "provider_id", name="uq_provider_provider_id"),
    )
    op.create_index(
        op.f("ix_user_oauth_providers_user_id"),
        "user_oauth_providers",
        ["user_id"],
    )
