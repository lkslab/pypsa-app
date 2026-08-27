"""Alembic migration helpers."""

from pathlib import Path

from alembic import command
from alembic.config import Config


def run_migrations() -> None:
    """Upgrade the DB to the latest schema."""
    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent))
    command.upgrade(cfg, "head")
