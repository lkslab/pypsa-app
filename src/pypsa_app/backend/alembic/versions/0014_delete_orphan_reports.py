"""Delete legacy reports that have no project.

Reports are always created inside a project now, so rows left with a null
project_id are unreachable in the UI. The column stays nullable because the
agent backchannel may still write null for unscoped sessions.

Revision ID: 0014
Revises: 0013
Create Date: 2026-08-18

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0014"
down_revision: str | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Association rows go first because SQLite may run without FK enforcement,
    # so ondelete="CASCADE" cannot be relied on here.
    op.execute(
        sa.text(
            "DELETE FROM report_networks WHERE report_id IN "
            "(SELECT id FROM reports WHERE project_id IS NULL)"
        )
    )
    op.execute(sa.text("DELETE FROM reports WHERE project_id IS NULL"))


def downgrade() -> None:
    """No-op. The deleted reports are unrecoverable."""
