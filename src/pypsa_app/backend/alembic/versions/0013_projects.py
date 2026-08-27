"""Projects as containers for networks, runs, sessions and reports.

Revision ID: 0013
Revises: 0012
Create Date: 2026-08-17

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0013"
down_revision: str | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Tables that gain a project_id back-reference.
MEMBER_TABLES = ("networks", "runs", "agent_sessions", "reports")

# The 'visibility' enum type already exists from revision 0001, so the Postgres
# variant must be the dialect-specific ENUM with create_type=False. Generic
# sa.Enum ignores create_type and would emit a duplicate CREATE TYPE here.
VISIBILITY = sa.Enum(
    "public", "private", name="visibility", native_enum=True
).with_variant(
    postgresql.ENUM("public", "private", name="visibility", create_type=False),
    "postgresql",
)


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        # Reuses the shared 'visibility' enum type created for networks.
        sa.Column("visibility", VISIBILITY, nullable=False, server_default="private"),
        sa.Column(
            "created_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_projects_user_id", "projects", ["user_id"])
    op.create_index("ix_projects_visibility", "projects", ["visibility"])

    for table in MEMBER_TABLES:
        with op.batch_alter_table(table) as batch_op:
            batch_op.add_column(sa.Column("project_id", sa.Uuid(), nullable=True))
            batch_op.create_foreign_key(
                f"fk_{table}_project_id",
                "projects",
                ["project_id"],
                ["id"],
                ondelete="SET NULL",
            )
        op.create_index(f"ix_{table}_project_id", table, ["project_id"])


def downgrade() -> None:
    for table in MEMBER_TABLES:
        op.drop_index(f"ix_{table}_project_id", table_name=table)
        with op.batch_alter_table(table) as batch_op:
            batch_op.drop_constraint(f"fk_{table}_project_id", type_="foreignkey")
            batch_op.drop_column("project_id")

    op.drop_index("ix_projects_visibility", table_name="projects")
    op.drop_index("ix_projects_user_id", table_name="projects")
    op.drop_table("projects")
