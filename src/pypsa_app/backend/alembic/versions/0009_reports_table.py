"""Reports become their own table; drop the blob on networks.

No data migration: the old blob held a react-grid-layout dashboard (x/y/w/h per
card), which does not translate into a document of sections, and every network
gets a better starting report from the server-side template. The app is
pre-release, so nothing is owed to those blobs.

Revision ID: 0009
Revises: 0008
Create Date: 2026-08-04

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "reports",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("content", sa.JSON(), nullable=False),
        sa.Column(
            "created_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.TIMESTAMP(), server_default=sa.func.now(), nullable=False
        ),
    )
    op.create_index("ix_reports_user_id", "reports", ["user_id"])

    op.create_table(
        "report_networks",
        sa.Column(
            "report_id",
            sa.Uuid(),
            sa.ForeignKey("reports.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "network_id",
            sa.Uuid(),
            sa.ForeignKey("networks.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("position", sa.Integer(), nullable=False),
    )
    op.create_index("ix_report_networks_network_id", "report_networks", ["network_id"])

    op.drop_column("networks", "reports")


def downgrade() -> None:
    op.add_column("networks", sa.Column("reports", sa.JSON(), nullable=True))
    op.drop_index("ix_report_networks_network_id", table_name="report_networks")
    op.drop_table("report_networks")
    op.drop_index("ix_reports_user_id", table_name="reports")
    op.drop_table("reports")
