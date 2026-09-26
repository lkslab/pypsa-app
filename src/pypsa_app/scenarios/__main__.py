"""`python -m pypsa_app.scenarios`: record, list and restore scenarios.

Runs against the data dir the settings resolve to (`DATA_DIR`, `.env`), the
same one the instance you are looking at serves from, so a state reached in
the browser is recorded with one command while the server keeps running.
Restoring here is for resetting a scenario in a running instance's data dir;
starting a fresh instance into scenarios is `pypsa-app --scenario`.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import TYPE_CHECKING

import click
from sqlalchemy import select

from pypsa_app.backend.database import get_engine, new_session
from pypsa_app.backend.migrations import verify_schema
from pypsa_app.backend.models import Project
from pypsa_app.scenarios.manifest import (
    SIZE_WARNING_BYTES,
    ScenarioError,
    list_scenarios,
    read_meta,
    scenarios_root,
)
from pypsa_app.scenarios.record import record_scenario
from pypsa_app.scenarios.restore import restore_into_current_data_dir

if TYPE_CHECKING:
    from sqlalchemy.orm import Session


@click.group()
def cli() -> None:
    """Record and restore frozen development scenarios."""


@cli.command("record")
@click.argument("project")
@click.argument("name")
@click.option(
    "--dest",
    type=click.Path(path_type=Path),
    help="Where to write; default <scenarios root>/NAME",
)
@click.option(
    "--title", help="Scenario title; also names the restored project 'Scenario: TITLE'"
)
@click.option("--description", help="One line on what state this is")
@click.option(
    "--open",
    "open_path",
    help="Path to open after restore; {project} {session} {report} {network}",
)
@click.option("--force", is_flag=True, help="Replace an existing scenario dir")
def record(
    project: str,
    name: str,
    dest: Path | None,
    title: str | None,
    description: str | None,
    open_path: str | None,
    force: bool,  # noqa: FBT001 click flag
) -> None:
    """Record PROJECT (an id or a unique name) as the scenario NAME."""
    verify_schema(get_engine())
    target = dest or scenarios_root() / name
    with new_session() as db:
        row = _find_project(db, project)
        try:
            result = record_scenario(
                db,
                row,
                target,
                name=name,
                title=title,
                description=description,
                open_path=open_path,
                force=force,
            )
        except ScenarioError as exc:
            raise click.ClickException(str(exc)) from exc
    click.echo(f"Recorded {result.meta.title!r} to {result.path}")
    click.echo(
        f"   {result.networks} network(s), {result.sessions} session(s), "
        f"{result.messages} message(s), {result.size / 1e6:.1f} MB"
    )
    if result.size > SIZE_WARNING_BYTES:
        click.echo(
            "   Larger than a committed scenario should be; record a project "
            "with a smaller network, or keep it under scenarios/local/."
        )


@cli.command("list")
def list_cmd() -> None:
    """List the scenarios under the scenarios root."""
    root = scenarios_root()
    paths = list_scenarios(root)
    if not paths:
        click.echo(f"No scenarios under {root}")
        return
    for path in paths:
        meta = read_meta(path)
        line = f"{meta.name:<24} {meta.title}"
        if meta.description:
            line += f"  ({meta.description})"
        click.echo(line)


@cli.command("restore")
@click.argument("scenarios", nargs=-1, required=True)
@click.option("--provision", is_flag=True, help="Clone the workflow too")
def restore(scenarios: tuple[str, ...], provision: bool) -> None:  # noqa: FBT001 click flag
    """Restore SCENARIOS (names, paths or `all`) into the current data dir,
    replacing an earlier restore of the same scenario."""
    try:
        restored = restore_into_current_data_dir(list(scenarios), provision=provision)
    except ScenarioError as exc:
        raise click.ClickException(str(exc)) from exc
    for item in restored:
        click.echo(f"{item.meta.title}: {item.open_path}")


def _find_project(db: Session, spec: str) -> Project:
    try:
        project_id = uuid.UUID(spec)
    except ValueError:
        project_id = None
    if project_id is not None:
        found = db.get(Project, project_id)
        if found is None:
            msg = f"no project with id {spec}"
            raise click.ClickException(msg)
        return found
    matches = list(db.scalars(select(Project).where(Project.name == spec)))
    if len(matches) == 1:
        return matches[0]
    if not matches:
        msg = f"no project named {spec!r}"
        raise click.ClickException(msg)
    ids = ", ".join(str(p.id) for p in matches)
    msg = f"several projects are named {spec!r}: {ids}"
    raise click.ClickException(msg)


if __name__ == "__main__":
    cli()
