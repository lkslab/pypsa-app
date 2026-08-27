"""Upload-recovery hardening: lease/attempt columns and network dedup index.

Adds runs.import_claimed_at (advisory lease) and runs.import_attempts (crash-loop
cap), dedups any duplicate networks the pre-fix bug produced, then makes
networks(user_id, file_hash) unique so a concurrent double-import folds into one.

Revision ID: 0021
Revises: 0020
Create Date: 2026-08-21

"""

from collections import defaultdict
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _dedup_networks() -> None:
    """Collapse pre-existing duplicate (user_id, file_hash) networks to one row.

    Keeps the earliest row per group and repoints report links to it, so the
    unique index can be created without a constraint violation.
    """
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT user_id, file_hash, id, created_at FROM networks "
            "WHERE file_hash IS NOT NULL"
        )
    ).fetchall()

    groups: dict[tuple, list] = defaultdict(list)
    for user_id, file_hash, net_id, created_at in rows:
        groups[(user_id, file_hash)].append((created_at, net_id))

    for members in groups.values():
        if len(members) < 2:  # noqa: PLR2004
            continue
        # Earliest created_at wins, id breaks ties. None created_at sorts last.
        members.sort(key=lambda m: (m[0] is None, m[0], str(m[1])))
        keeper = members[0][1]
        for _, dup in members[1:]:
            # Drop links that would collide on the (report_id, network_id) PK.
            bind.execute(
                sa.text(
                    "DELETE FROM report_networks WHERE network_id = :dup "
                    "AND report_id IN (SELECT report_id FROM report_networks "
                    "WHERE network_id = :keeper)"
                ),
                {"dup": dup, "keeper": keeper},
            )
            bind.execute(
                sa.text(
                    "UPDATE report_networks SET network_id = :keeper "
                    "WHERE network_id = :dup"
                ),
                {"dup": dup, "keeper": keeper},
            )
            bind.execute(sa.text("DELETE FROM networks WHERE id = :dup"), {"dup": dup})


def upgrade() -> None:
    op.add_column("runs", sa.Column("import_claimed_at", sa.TIMESTAMP(), nullable=True))
    op.add_column(
        "runs",
        sa.Column(
            "import_attempts",
            sa.Integer(),
            server_default="0",
            nullable=False,
        ),
    )
    _dedup_networks()
    op.create_index(
        "uq_networks_user_file_hash",
        "networks",
        ["user_id", "file_hash"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_networks_user_file_hash", table_name="networks")
    op.drop_column("runs", "import_attempts")
    op.drop_column("runs", "import_claimed_at")
