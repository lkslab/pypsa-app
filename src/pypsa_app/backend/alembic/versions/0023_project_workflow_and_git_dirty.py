"""Pin a project's workflow and record the run's observed git dirtiness.

Adds projects.workflow_url (set on a project's first run) and runs.git_dirty
(synced from the keyed workdir's git state).

Revision ID: 0023
Revises: 0022
Create Date: 2026-08-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0023"
down_revision: str | None = "0022"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("workflow_url", sa.Text(), nullable=True))
    op.add_column("runs", sa.Column("git_dirty", sa.Boolean(), nullable=True))


def downgrade() -> None:
    op.drop_column("runs", "git_dirty")
    op.drop_column("projects", "workflow_url")
