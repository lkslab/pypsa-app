from logging.config import fileConfig
from typing import Any, Literal

from sqlalchemy import engine_from_config, pool
from sqlalchemy.sql.elements import False_, True_

from alembic import context
from pypsa_app.backend.models import Base
from pypsa_app.backend.settings import settings

# this is the Alembic Config object, which provides
# access to the values within the .ini file in use.
config = context.config

# Interpret the config file for Python logging.
# This line sets up loggers basically. disable_existing_loggers defaults to
# True, which would silently disable every logger not named in alembic.ini's
# tiny [loggers] list (root, sqlalchemy, alembic) for the rest of the
# process -- including libraries configuring loggers of their own in-process,
# such as the agent's own logging.
if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

# What autogenerate diffs the database against. Empty unless models has been
# imported, which is what the import above is for.
target_metadata = Base.metadata

# other values from the config, defined by the needs of env.py,
# can be acquired:
# my_important_option = config.get_main_option("my_important_option")
# ... etc.


def render_item(type_: str, obj: Any, autogen_context: Any) -> str | Literal[False]:
    """Render boolean server defaults portably.

    Autogenerate renders a boolean server_default as the dialect-dependent
    sa.text("0"), which then fails to upgrade on Postgres. Emit the portable
    sa.false()/sa.true() instead. Everything else falls through to alembic's
    default rendering by returning False.
    """
    if type_ == "server_default" and isinstance(obj.arg, False_):
        return "sa.false()"
    if type_ == "server_default" and isinstance(obj.arg, True_):
        return "sa.true()"
    return False


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode.

    This configures the context with just a URL
    and not an Engine, though an Engine is acceptable
    here as well.  By skipping the Engine creation
    we don't even need a DBAPI to be available.

    Calls to context.execute() here emit the given string to the
    script output.

    """
    url = settings.database_url
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        render_item=render_item,
        render_as_batch=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode.

    In this scenario we need to create an Engine
    and associate a connection with the context.

    """
    cfg = config.get_section(config.config_ini_section, {})
    cfg["sqlalchemy.url"] = settings.database_url

    connectable = engine_from_config(
        cfg,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        if connection.dialect.name == "sqlite":
            # A batch copy drops the parent table, which with foreign keys on
            # cascades into child rows.
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            render_item=render_item,
            render_as_batch=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
