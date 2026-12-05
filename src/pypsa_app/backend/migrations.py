"""Runtime Alembic operations: upgrade to head and guard the live schema.

Lives outside the ruff-ignored alembic package so its logic is linted and
covered. Every entry point prepares the database through `prepare_database`:
the app lifespan, the CLI's pre-boot registration and the `manage` commands.
Alembic keeps a revision chain rooted at 0086: any database stamped on the
chain upgrades to head at boot. The guard has no off switch: a stamp the chain
does not know, or a schema that does not match this build after the upgrade,
refuses to boot.
"""

import logging
from pathlib import Path
from typing import Any

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from alembic.script.revision import ResolutionError
from alembic.util.exc import CommandError
from sqlalchemy import Engine

from pypsa_app.backend.database import get_engine
from pypsa_app.backend.models import Base
from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)

_ALEMBIC_DIR = Path(__file__).parent / "alembic"


class SchemaDriftError(RuntimeError):
    """Live database does not match this build.

    The message is operator-facing and lists the differences, or names the
    unknown revision the database is stamped with. Raised at boot, before the
    app serves, so a filesystem path in the message is fine here.
    """


def _config(script_location: Path = _ALEMBIC_DIR) -> Config:
    cfg = Config()
    cfg.set_main_option("script_location", str(script_location))
    return cfg


def run_migrations(script_location: Path = _ALEMBIC_DIR) -> None:
    """Upgrade the database to head, refusing an unknown stamped revision.

    Before upgrading, read the stamped revision. If ``alembic_version`` holds a
    revision this build's script directory does not know, raise
    ``SchemaDriftError`` naming it rather than letting alembic fail with a raw
    ``CommandError``: a database stamped before the chain root, or on a branch
    this build never had, fails loudly. A fresh database (no stamp) or one
    stamped anywhere on the chain proceeds to upgrade. ``script_location``
    swaps in another alembic directory, for tests that extend the chain.
    """
    cfg = _config(script_location)
    script = ScriptDirectory.from_config(cfg)
    with get_engine().connect() as conn:
        stamped = MigrationContext.configure(conn).get_current_revision()
    if stamped is not None:
        try:
            script.get_revision(stamped)
        # get_revision wraps an unknown id's ResolutionError in a CommandError,
        # so catch both rather than let the raw alembic error leak.
        except (ResolutionError, CommandError):
            if settings.db_reset_on_drift:
                _reset_schema(get_engine(), stamped)
            else:
                head = script.get_current_head()
                msg = (
                    f"Database is stamped with revision {stamped}, which this "
                    f"build does not know (head is {head}). It predates this "
                    "build's migration chain or comes from a branch it never "
                    "had: recreate the database."
                )
                raise SchemaDriftError(msg) from None
    command.upgrade(cfg, "head")


def _reset_schema(engine: Engine, stamped: str) -> None:
    """Drop everything so the upgrade rebuilds from scratch, behind
    ``db_reset_on_drift`` for disposable stacks.

    Postgres drops and recreates ``public``, SQLite drops every ORM table plus the
    alembic stamp.
    """
    logger.warning(
        "db_reset_on_drift: dropping the schema stamped with unknown revision %s",
        stamped,
    )
    with engine.begin() as conn:
        if engine.dialect.name == "sqlite":
            Base.metadata.drop_all(conn)
            conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
        else:
            conn.exec_driver_sql("DROP SCHEMA public CASCADE")
            conn.exec_driver_sql("CREATE SCHEMA public")


def _difference_target(entry: tuple[Any, ...]) -> str:
    """The subject of one compare_metadata difference, for the message."""
    kind = entry[0]
    if kind in ("add_table", "remove_table"):
        return str(entry[1].name)
    if kind in ("add_column", "remove_column"):
        return f"{entry[2]}.{entry[3].name}"
    if kind.startswith("modify_"):
        return f"{entry[2]}.{entry[3]}"
    if kind in ("add_index", "remove_index"):
        return str(entry[1].name)
    # Constraint ops (add/remove of foreign key, unique, primary, check).
    obj = entry[1]
    return str(getattr(obj, "name", None) or repr(obj))


def verify_schema(engine: Engine) -> None:
    """Raise if the live schema diverges from ``Base.metadata``.

    Uses the same ``compare_metadata`` autogenerate runs. An empty diff returns;
    anything else raises ``SchemaDriftError`` listing each difference and telling
    the operator to recreate the database: after an upgrade to head, a
    difference means no revision of the chain reconciles the two.
    """
    with engine.connect() as conn:
        context = MigrationContext.configure(conn)
        diff = compare_metadata(context, Base.metadata)

    # Alembic groups per-column modify_* entries into a nested list, so flatten
    # one level to render each difference on its own line.
    entries: list[tuple[Any, ...]] = []
    for entry in diff:
        if isinstance(entry, list):
            entries.extend(entry)
        else:
            entries.append(entry)
    if not entries:
        return

    detail = "\n".join(f"  {e[0]}: {_difference_target(e)}" for e in entries)
    if engine.dialect.name == "sqlite":
        recreate = f"delete the database file {engine.url.database} and restart"
    else:
        recreate = "drop and recreate the database"
    msg = (
        f"Live database schema does not match this build: "
        f"{len(entries)} difference(s).\n"
        f"{detail}\n"
        f"No migration reconciles the two: {recreate}."
    )
    raise SchemaDriftError(msg)


def prepare_database() -> None:
    """Create the data directory, migrate to head, then verify the schema.

    The server lifespan, `register` and every `manage` command call this.
    """
    # The default SQLite file lives here, so the directory must exist first.
    data_dir = settings.data_dir_path
    private = settings.data_dir_private
    if private:
        data_dir.parent.mkdir(parents=True, exist_ok=True)
        data_dir.mkdir(mode=0o700, exist_ok=True)
        data_dir.chmod(0o700)
    else:
        data_dir.mkdir(parents=True, exist_ok=True)
    run_migrations()
    if private:
        engine = get_engine()
        if engine.dialect.name == "sqlite" and engine.url.database:
            db_file = Path(engine.url.database)
            if db_file.exists():
                db_file.chmod(0o600)
    verify_schema(get_engine())
