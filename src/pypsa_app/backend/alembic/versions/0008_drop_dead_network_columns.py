"""Drop networks.is_external.

Residue: it had no writer anywhere, which left the remove_file delete
parameter gated on a branch that could never be taken. This revision also
dropped topology_svg, until that column was removed from 0001 itself.

Revision ID: 0008
Revises: 0007
Create Date: 2026-08-03

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0008"
down_revision: str | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_column("networks", "is_external")


def downgrade() -> None:
    op.add_column(
        "networks",
        sa.Column(
            "is_external",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
