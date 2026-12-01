"""drop report cells

Revision ID: 0078
Revises: 0077
Create Date: 2026-12-01 00:00:00.000000

"""

from collections.abc import Sequence

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "0078"
down_revision: str | Sequence[str] | None = "0077"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Drop the report cell tables and the cell_run jobs left over from them."""
    bind = op.get_bind()
    # No worker lane serves a cell_run job any more, and an open one would sit on
    # the uq_jobs_ref_open index.
    bind.execute(sa.text("DELETE FROM jobs WHERE kind = 'cell_run'"))
    op.drop_table("report_cells")
    op.drop_table("report_runs")


def downgrade() -> None:
    """Downgrade schema."""
    msg = "Dropping the report cell tables cannot be undone."
    raise NotImplementedError(msg)
