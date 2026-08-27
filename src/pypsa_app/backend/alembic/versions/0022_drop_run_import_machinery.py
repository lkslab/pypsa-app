"""Drop the run output-import machinery.

Runs stranded in UPLOADING are settled as ERROR, the status value itself is
removed, and the import/cache columns go away with the pipeline that used them.

Revision ID: 0022
Revises: 0021
Create Date: 2026-08-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUSES = (
    "PENDING",
    "SETUP",
    "RUNNING",
    "COMPLETED",
    "FAILED",
    "ERROR",
    "CANCELLED",
)


def _recreate_run_status_enum(values: tuple[str, ...]) -> None:
    """Swap the postgres run_status enum for one with the given values.

    SQLite stores the status as plain text, so only postgres needs the dance.
    """
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute("ALTER TYPE run_status RENAME TO run_status_old")
    rendered = ", ".join(f"'{v}'" for v in values)
    op.execute(f"CREATE TYPE run_status AS ENUM ({rendered})")  # noqa: S608 values are a fixed literal tuple
    op.execute(
        "ALTER TABLE runs ALTER COLUMN status "
        "TYPE run_status USING status::text::run_status"
    )
    op.execute("DROP TYPE run_status_old")


def upgrade() -> None:
    op.execute("UPDATE runs SET status = 'ERROR' WHERE status = 'UPLOADING'")
    _recreate_run_status_enum(_STATUSES)
    op.drop_column("runs", "import_networks")
    op.drop_column("runs", "import_claimed_at")
    op.drop_column("runs", "import_attempts")
    op.drop_column("runs", "cache")


def downgrade() -> None:
    op.add_column("runs", sa.Column("cache", sa.JSON(), nullable=True))
    op.add_column(
        "runs",
        sa.Column("import_attempts", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column("runs", sa.Column("import_claimed_at", sa.TIMESTAMP(), nullable=True))
    op.add_column("runs", sa.Column("import_networks", sa.JSON(), nullable=True))
    _recreate_run_status_enum(
        _STATUSES[:3] + ("UPLOADING",) + _STATUSES[3:],
    )
