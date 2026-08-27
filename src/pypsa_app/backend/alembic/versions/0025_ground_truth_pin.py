"""Record a project's ground-truth workflow SHA and drop per-run ref switching.

Adds the immutable pin columns to projects and a per-turn tree_sha to agent
messages. Backfills each project's pin from its earliest run that recorded a
git_sha; the clone-HEAD fallback is left to the lazy repair in the service layer.

Revision ID: 0025
Revises: 0024
Create Date: 2026-08-24

"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("projects", sa.Column("workflow_sha", sa.String(40), nullable=True))
    op.add_column("projects", sa.Column("workflow_ref", sa.String(255), nullable=True))
    op.add_column("agent_messages", sa.Column("tree_sha", sa.String(40), nullable=True))

    # Pin each project to the git_sha of its earliest run that recorded one.
    op.execute(
        """
        UPDATE projects
        SET workflow_sha = (
            SELECT r.git_sha
            FROM runs r
            WHERE r.project_id = projects.id
              AND r.git_sha IS NOT NULL
            ORDER BY r.created_at, r.job_id
            LIMIT 1
        )
        WHERE workflow_sha IS NULL
        """
    )


def downgrade() -> None:
    op.drop_column("agent_messages", "tree_sha")
    op.drop_column("projects", "workflow_ref")
    op.drop_column("projects", "workflow_sha")
