"""Seed the demo deployment with users, networks, and synthetic runs.

Lives in the (gitignored) demo/ directory so demo-only fixtures stay out of
the shipped library. Source artifacts in --from:

    logs_sample.txt          # log content shared by every run (wrapped with notice)
    outputs_sample.json      # outputs list shared by every run
    workflow_template.json   # workflow template; status-aware payload per run
    *.nc                     # PyPSA networks imported as the demo user's library

Runs are wired to env-declared file:// backends; this script does NOT create
backend rows. SNAKEDISPATCH_BACKENDS must list:
    Local Workstation=file:///srv/demo_fixtures,
    HPC Cluster (TUB)=file:///srv/demo_fixtures,
    AWS Batch (eu-west-1)=file:///srv/demo_fixtures

Per-run fixtures are written under each backend's fixture_root:
    {fixture_root}/{job_id}/logs.txt
    {fixture_root}/{job_id}/outputs.json
    {fixture_root}/{job_id}/workflow.json

Usage:
    python /seed/seed.py --from /seed/data [--reset]
"""

import copy
import json
import os
import random
import shutil
import sys
import uuid
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import urlparse

import click


_RUN_STATUS_TO_WORKFLOW_STATUS = {
    "COMPLETED": "SUCCESS",
    "UPLOADING": "SUCCESS",
    "FAILED": "FAILED",
    "ERROR": "ERROR",
    "CANCELLED": "CANCELLED",
    "RUNNING": "RUNNING",
    "SETUP": "PENDING",
    "PENDING": "PENDING",
}


def _build_demo_workflow(template: dict, run_status: str, rng: random.Random) -> dict:
    """Return a workflow payload whose jobs match the given run status."""
    payload = copy.deepcopy(template)
    target = _RUN_STATUS_TO_WORKFLOW_STATUS.get(run_status, "PENDING")
    now = datetime.now(UTC)

    all_jobs = [job for rule in payload.get("rules", []) for job in rule.get("jobs", [])]
    total = len(all_jobs)

    finished = 0
    running_count = 0
    failed_index = -1
    if target == "SUCCESS":
        finished = total
    elif target in {"FAILED", "ERROR"}:
        finished = max(1, int(total * rng.uniform(0.6, 0.95)))
        failed_index = finished
    elif target == "CANCELLED":
        finished = max(1, int(total * rng.uniform(0.2, 0.7)))
    elif target == "RUNNING":
        finished = max(0, int(total * rng.uniform(0.1, 0.6)))
        running_count = min(total - finished, rng.randint(1, 4))

    for idx, job in enumerate(all_jobs):
        if target in {"FAILED", "ERROR"}:
            if idx < finished:
                job["status"] = "SUCCESS"
            elif idx == failed_index:
                job["status"] = "FAILED"
            else:
                job["status"] = "PENDING"
                job["started_at"] = None
                job["completed_at"] = None
        elif target == "CANCELLED":
            if idx < finished:
                job["status"] = "SUCCESS"
            else:
                job["status"] = "CANCELLED"
                job["started_at"] = None
                job["completed_at"] = None
        elif target == "RUNNING":
            if idx < finished:
                job["status"] = "SUCCESS"
            elif idx < finished + running_count:
                job["status"] = "RUNNING"
                job["started_at"] = (
                    now - timedelta(seconds=rng.randint(30, 600))
                ).isoformat()
                job["completed_at"] = None
            else:
                job["status"] = "PENDING"
                job["started_at"] = None
                job["completed_at"] = None
        elif target == "SUCCESS":
            job["status"] = "SUCCESS"
        else:
            job["status"] = "PENDING"
            job["started_at"] = None
            job["completed_at"] = None

    for rule in payload.get("rules", []):
        jobs = rule.get("jobs", [])
        rule["jobs_finished"] = sum(1 for j in jobs if j.get("status") == "SUCCESS")
        rule["total_job_count"] = len(jobs)

    payload["status"] = target
    payload["total_job_count"] = total
    payload["jobs_finished"] = sum(1 for j in all_jobs if j.get("status") == "SUCCESS")
    if target != "SUCCESS":
        payload["completed_at"] = None
    return payload


# (username, email, role, avatar_url, created_days_ago, last_login_hours_ago)
DEMO_USERS: tuple[tuple[str, str, str, str | None, int, float | None], ...] = (
    ("demo", "demo@example.org", "admin", None, 3, 0.5),
    ("lkstrp", "lkstrp@pm.me", "admin", "https://github.com/lkstrp.png", 30, 24),
    ("henry.hertz", "henry.hertz@example.org", "user", "https://i.pravatar.cc/300?img=33", 21, 120),
    ("kelvin.kline", "kelvin.kline@example.org", "pending", "https://i.pravatar.cc/300?img=44", 1, None),
    ("maggie.megawatt", "maggie.megawatt@example.org", "user", "https://i.pravatar.cc/300?img=5", 14, 48),
    ("github-bot", "github-bot@example.org", "bot", "https://github.com/github.png", 27, 1),
)

DEMO_BACKEND_NAMES: tuple[str, ...] = (
    "Local Workstation",
    "HPC Cluster (TUB)",
    "AWS Batch (eu-west-1)",
)

GITHUB_BOT_API_KEY_NAME = "github-bot demo key"
GITHUB_BOT_API_KEY_RAW = "demo-pypsa-github-bot-readonly-token-0000"  # noqa: S105

RUN_WORKFLOWS: tuple[tuple[str, int], ...] = (
    ("https://github.com/PyPSA/pypsa-eur", 70),
    ("https://github.com/PyPSA/pypsa-de", 20),
    ("https://github.com/lkstrp/pypsa-eur", 10),
)

RUN_FEATURE_BRANCHES: tuple[str, ...] = (
    "fix-simplify-network",
    "split-build-shapes",
    "split-energy-totals",
    "avoid-network-loads",
    "fix-scigrid-versions",
    "fix/setup-dask",
    "fix/blacklist-atlite-5-0-0",
    "perf/atlite-auto-chunks",
    "another-test",
)

RUN_CONFIGS: tuple[tuple[str, int], ...] = (
    ("config/test/config.validator.yaml", 88),
    ("config/test/config.electricity.yaml", 8),
    ("config/test/config.perfect.yaml", 2),
    ("config/test/config.overnight.yaml", 2),
)

# PENDING and SETUP are intentionally absent - exactly one of each is added
# after the main loop so the demo shows them in their "just started" state.
RUN_STATUSES: tuple[tuple[str, int], ...] = (
    ("COMPLETED", 62),
    ("FAILED", 22),
    ("CANCELLED", 14),
    ("RUNNING", 1),
    ("ERROR", 1),
)

RUN_COUNTS: dict[str, int] = {
    "lkstrp": 44,
    "henry.hertz": 46,
    "maggie.megawatt": 36,
    "github-bot": 60,
}

RUN_USER_BACKENDS: dict[str, tuple[str, ...]] = {
    "lkstrp": ("Local Workstation", "HPC Cluster (TUB)", "AWS Batch (eu-west-1)"),
    "henry.hertz": ("HPC Cluster (TUB)",),
    "maggie.megawatt": ("AWS Batch (eu-west-1)",),
    "github-bot": ("Local Workstation", "HPC Cluster (TUB)", "AWS Batch (eu-west-1)"),
}

RUN_TIME_WINDOW_DAYS = 120
RUN_RANDOM_SEED = 20260519

# Informational; admins (demo, lkstrp) bypass via RUNS_MANAGE_ALL.
DEMO_BACKEND_ASSIGNMENTS: dict[str, tuple[str, ...]] = {
    "demo": (),
    "lkstrp": ("Local Workstation", "HPC Cluster (TUB)", "AWS Batch (eu-west-1)"),
    "henry.hertz": ("HPC Cluster (TUB)",),
    "kelvin.kline": (),
    "maggie.megawatt": ("AWS Batch (eu-west-1)",),
    "github-bot": ("Local Workstation", "HPC Cluster (TUB)", "AWS Batch (eu-west-1)"),
}


def _fixture_roots(backends: Iterable) -> set[Path]:
    """Resolve file:// URLs of demo backends into a deduped set of local paths."""
    roots: set[Path] = set()
    for backend in backends:
        parsed = urlparse(backend.url)
        if parsed.scheme != "file":
            click.echo(
                f"Backend {backend.name!r} has non-file URL {backend.url!r} - skipping fixtures",
                err=True,
            )
            continue
        roots.add(Path(parsed.path))
    return roots


def _write_run_fixtures(
    fixture_root: Path,
    job_id: uuid.UUID,
    logs_body: str,
    outputs_payload: list[dict],
    workflow_payload: dict | None,
) -> None:
    """Write per-job logs.txt, outputs.json, workflow.json under fixture_root."""
    job_dir = fixture_root / str(job_id)
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "logs.txt").write_text(logs_body)
    (job_dir / "outputs.json").write_text(json.dumps(outputs_payload))
    if workflow_payload is not None:
        (job_dir / "workflow.json").write_text(json.dumps(workflow_payload))


@click.command()
@click.option(
    "--from",
    "source_dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Directory containing logs_sample.txt, outputs_sample.json, workflow_template.json, *.nc",
)
@click.option(
    "--reset",
    is_flag=True,
    help="Delete existing demo runs/networks before reseeding.",
)
def main(source_dir: Path, reset: bool) -> None:
    """Seed the demo deployment."""
    os.environ["DEMO_MODE"] = "true"
    os.environ["LOCAL_MODE"] = "false"

    from sqlalchemy import select  # noqa: PLC0415

    from pypsa_app.backend.auth.authenticate import (  # noqa: PLC0415
        ensure_demo_user,
        hash_api_key,
    )
    from pypsa_app.backend.database import SessionLocal  # noqa: PLC0415
    from pypsa_app.backend.models import (  # noqa: PLC0415
        ApiKey,
        Network,
        Run,
        RunStatus,
        SnakedispatchBackend,
        User,
        UserRole,
        Visibility,
    )
    from pypsa_app.backend.services.network_import import (  # noqa: PLC0415
        import_network_file,
    )
    from pypsa_app.backend.settings import settings  # noqa: PLC0415

    settings.networks_path.mkdir(parents=True, exist_ok=True)

    logs_template = (source_dir / "logs_sample.txt").read_text()
    outputs_template = json.loads((source_dir / "outputs_sample.json").read_text())
    workflow_template = json.loads((source_dir / "workflow_template.json").read_text())

    notice = (
        "============================================================\n"
        "DEMO INSTANCE - example logs\n"
        "------------------------------------------------------------\n"
        "These logs are a static sample shared by every run on this\n"
        "demo. They don't match the shown rules and status.\n"
        "============================================================\n"
    )
    logs_body = f"{notice}\n{logs_template.replace(notice, '').strip()}\n{notice}"

    nc_files = sorted(source_dir.glob("*.nc"))
    now = datetime.now(UTC)

    with SessionLocal() as db:
        demo_user = ensure_demo_user(db)

        system_user = db.scalars(select(User).where(User.username == "system")).first()
        if system_user:
            db.delete(system_user)
            db.commit()
            click.echo("Removed stray 'system' user")

        upserted = 0
        for (
            username,
            email,
            role,
            avatar_url,
            created_days_ago,
            last_login_hours_ago,
        ) in DEMO_USERS:
            created_at = now - timedelta(days=created_days_ago)
            last_login = (
                now - timedelta(hours=last_login_hours_ago)
                if last_login_hours_ago is not None
                else None
            )
            existing = db.scalars(select(User).where(User.username == username)).first()
            if existing:
                existing.email = email
                existing.role = UserRole(role)
                existing.avatar_url = avatar_url
                existing.created_at = created_at
                existing.last_login = last_login
            else:
                db.add(
                    User(
                        username=username,
                        email=email,
                        role=UserRole(role),
                        avatar_url=avatar_url,
                        created_at=created_at,
                        last_login=last_login,
                    )
                )
            upserted += 1
        db.commit()
        click.echo(f"Upserted {upserted}/{len(DEMO_USERS)} demo user(s)")

        # Backends are env-declared and synced by lifespan. Look them up by name.
        backends = db.scalars(
            select(SnakedispatchBackend).where(
                SnakedispatchBackend.name.in_(DEMO_BACKEND_NAMES)
            )
        ).all()
        backends_by_name = {b.name: b for b in backends}
        missing = set(DEMO_BACKEND_NAMES) - set(backends_by_name)
        if missing:
            click.echo(
                f"Missing backend row(s) {sorted(missing)}. "
                "Set SNAKEDISPATCH_BACKENDS=<name>=file://...,<name>=file://...,...",
                err=True,
            )
            sys.exit(1)

        total_links = 0
        for username, backend_names in DEMO_BACKEND_ASSIGNMENTS.items():
            user = db.scalars(select(User).where(User.username == username)).first()
            if user is None:
                continue
            user.backends = [backends_by_name[n] for n in backend_names]
            total_links += len(backend_names)
        db.commit()
        click.echo(f"Set {total_links} user-backend link(s)")

        # Wipe and re-seed runs (idempotent). Only touches managed users.
        managed_usernames = list(RUN_COUNTS)
        managed_users = db.scalars(
            select(User).where(User.username.in_(managed_usernames))
        ).all()
        managed_user_ids = [u.id for u in managed_users]
        users_by_username = {u.username: u for u in managed_users}

        if managed_user_ids:
            existing_runs = db.scalars(
                select(Run).where(Run.user_id.in_(managed_user_ids))
            ).all()
            for run in existing_runs:
                db.delete(run)
            db.commit()

        # Clear per-job fixture trees so stale dirs don't accumulate.
        fixture_roots = _fixture_roots(backends)
        for root in fixture_roots:
            if root.exists():
                for child in root.iterdir():
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
            else:
                root.mkdir(parents=True, exist_ok=True)

        rng = random.Random(RUN_RANDOM_SEED)  # noqa: S311

        def weighted_choice(pool: tuple[tuple[str, int], ...]) -> str:
            options, weights = zip(*pool, strict=True)
            return rng.choices(options, weights=weights, k=1)[0]

        def sample_git_ref() -> str:
            roll = rng.random()
            if roll < 0.45:
                return "master"
            if roll < 0.50:
                return "main"
            if roll < 0.75:
                return f"refs/pull/{rng.randint(1900, 2200)}/head"
            return rng.choice(RUN_FEATURE_BRANCHES)

        terminal_statuses = {
            RunStatus.COMPLETED,
            RunStatus.FAILED,
            RunStatus.CANCELLED,
            RunStatus.ERROR,
        }
        started_statuses = terminal_statuses | {RunStatus.RUNNING, RunStatus.UPLOADING}

        new_runs: list[Run] = []
        for username, count in RUN_COUNTS.items():
            owner = users_by_username.get(username)
            if owner is None:
                continue
            backend_pool = RUN_USER_BACKENDS.get(username) or tuple(backends_by_name)
            for _ in range(count):
                status = RunStatus(weighted_choice(RUN_STATUSES))
                if status in {RunStatus.PENDING, RunStatus.SETUP}:
                    days_ago = rng.uniform(0.0, 10 / 1440)
                elif status == RunStatus.UPLOADING:
                    days_ago = rng.uniform(0.0, 30 / 1440)
                elif status == RunStatus.RUNNING:
                    days_ago = min(7.0, rng.expovariate(1 / 0.6))
                else:
                    days_ago = min(RUN_TIME_WINDOW_DAYS, rng.expovariate(1 / 18))
                    if status == RunStatus.ERROR and days_ago < 5:
                        days_ago = rng.uniform(5, RUN_TIME_WINDOW_DAYS)
                created_at = now - timedelta(days=days_ago)
                started_at = (
                    created_at + timedelta(seconds=rng.randint(30, 600))
                    if status in started_statuses
                    else None
                )
                completed_at = (
                    (started_at or created_at)
                    + timedelta(minutes=rng.randint(5, 240))
                    if status in terminal_statuses
                    else None
                )
                exit_code = (
                    0
                    if status == RunStatus.COMPLETED
                    else rng.choice([1, 2, 137])
                    if status in {RunStatus.FAILED, RunStatus.ERROR}
                    else None
                )
                configfile = (
                    "config/test/config.validator.yaml"
                    if username == "github-bot"
                    else weighted_choice(RUN_CONFIGS)
                )
                workflow_pool = (
                    RUN_WORKFLOWS
                    if username == "lkstrp"
                    else tuple(item for item in RUN_WORKFLOWS if "lkstrp/" not in item[0])
                )
                run = Run(
                    job_id=uuid.uuid4(),
                    user_id=owner.id,
                    backend_id=backends_by_name[rng.choice(backend_pool)].id,
                    workflow=weighted_choice(workflow_pool),
                    configfile=configfile,
                    status=status,
                    visibility=Visibility.PUBLIC
                    if username == "github-bot"
                    else Visibility.PRIVATE,
                    created_at=created_at,
                    started_at=started_at,
                    completed_at=completed_at,
                    exit_code=exit_code,
                    git_ref=sample_git_ref(),
                    git_sha=f"{rng.randrange(16**40):040x}",
                )
                db.add(run)
                new_runs.append(run)

        # One SETUP, one PENDING for lkstrp (transient states for the demo).
        lkstrp_user = users_by_username.get("lkstrp")
        if lkstrp_user is not None:
            transient_specs = (
                (RunStatus.SETUP, timedelta(minutes=2)),
                (RunStatus.PENDING, timedelta(minutes=7)),
            )
            for status, age in transient_specs:
                run = Run(
                    job_id=uuid.uuid4(),
                    user_id=lkstrp_user.id,
                    backend_id=backends_by_name[
                        rng.choice(RUN_USER_BACKENDS["lkstrp"])
                    ].id,
                    workflow=weighted_choice(RUN_WORKFLOWS),
                    configfile=weighted_choice(RUN_CONFIGS),
                    status=status,
                    visibility=Visibility.PRIVATE,
                    created_at=now - age,
                    started_at=None,
                    completed_at=None,
                    exit_code=None,
                    git_ref=sample_git_ref(),
                    git_sha=f"{rng.randrange(16**40):040x}",
                )
                db.add(run)
                new_runs.append(run)

        db.commit()
        click.echo(f"Seeded {len(new_runs)} fake run(s)")

        # Force the top-25 most recent terminal runs to a 1 ERROR / 2 FAILED
        # mix at random positions (ERROR excluded from very top so the recent
        # activity looks mostly healthy).
        top_runs = db.scalars(
            select(Run)
            .where(Run.user_id.in_(managed_user_ids))
            .order_by(Run.created_at.desc())
            .limit(25)
        ).all()
        terminal_in_top = [r for r in top_runs if r.status in terminal_statuses]
        positions = list(range(len(terminal_in_top)))
        rng.shuffle(positions)
        failed_positions = set(positions[:2])
        for idx, run in enumerate(terminal_in_top):
            if idx in failed_positions:
                run.status = RunStatus.FAILED
                run.exit_code = rng.choice([1, 2, 137])
            else:
                run.status = RunStatus.COMPLETED
                run.exit_code = 0
        db.commit()

        # Per-run fixtures: logs + outputs + status-aware workflow under every
        # backend's fixture_root (all three backends share file:// dirs).
        all_runs = db.scalars(
            select(Run).where(Run.user_id.in_(managed_user_ids))
        ).all()
        written = 0
        for run in all_runs:
            # SETUP shows nothing yet - skip the fixture entirely so the
            # backend returns 404/empty.
            if run.status == RunStatus.SETUP:
                continue
            per_run_rng = random.Random(run.job_id.int & 0xFFFFFFFF)
            workflow_payload = _build_demo_workflow(
                workflow_template, run.status.value, per_run_rng
            )
            for root in fixture_roots:
                _write_run_fixtures(
                    root, run.job_id, logs_body, outputs_template, workflow_payload
                )
            written += 1
        click.echo(f"Wrote per-run fixtures for {written} run(s)")

        # github-bot static API key (demo is read-only, token is not sensitive).
        github_bot = db.scalars(
            select(User).where(User.username == "github-bot")
        ).first()
        if github_bot is not None:
            key_hash = hash_api_key(GITHUB_BOT_API_KEY_RAW)
            existing_key = db.scalars(
                select(ApiKey).where(ApiKey.key_hash == key_hash)
            ).first()
            if existing_key is None:
                db.add(
                    ApiKey(
                        name=GITHUB_BOT_API_KEY_NAME,
                        key_hash=key_hash,
                        key_prefix=GITHUB_BOT_API_KEY_RAW[:8],
                        user_id=github_bot.id,
                        created_at=now - timedelta(days=27),
                    )
                )
                db.commit()
                click.echo(f"Created github-bot API key: {GITHUB_BOT_API_KEY_RAW}")
            else:
                click.echo("github-bot API key already exists")

        # Demo network library: import .nc files as the demo user's networks.
        if reset:
            existing = db.scalars(
                select(Network).where(Network.user_id == demo_user.id)
            ).all()
            for network in existing:
                Path(network.file_path).unlink(missing_ok=True)
                db.delete(network)
            db.commit()
            user_dir = settings.networks_path / str(demo_user.id)
            if user_dir.exists():
                shutil.rmtree(user_dir, ignore_errors=True)
            click.echo(f"Reset: removed {len(existing)} existing demo network(s)")

        imported = 0
        for nc in nc_files:
            # Existing user-level network with the same filename? Skip - the
            # FK Network.filename has no unique constraint but the user expects
            # idempotence.
            already_present = db.scalars(
                select(Network)
                .where(Network.user_id == demo_user.id)
                .where(Network.filename == nc.name)
            ).first()
            if already_present is not None and not reset:
                continue
            staging = settings.networks_path / f"_seed_{nc.name}"
            shutil.copy2(nc, staging)
            try:
                network = import_network_file(
                    staging,
                    nc.name,
                    demo_user.id,
                    db,
                    visibility=Visibility.PUBLIC,
                    is_external=False,
                )
                db.commit()
                click.echo(f"Imported {nc.name} as {network.id}")
                imported += 1
            except Exception as e:  # noqa: BLE001
                staging.unlink(missing_ok=True)
                click.echo(f"Failed to import {nc.name}: {e}", err=True)

        # Per-completed-run network clones: hardlink the base network so each
        # COMPLETED run shows a "produced network" link in its detail view.
        base_net = db.scalars(
            select(Network)
            .where(Network.filename == "base_s_50_2050.nc")
            .where(Network.user_id == demo_user.id)
        ).first()
        if base_net is not None:
            stale_clones = db.scalars(
                select(Network).where(
                    Network.file_path.like("%/base_s_50_2050__%.nc")
                )
            ).all()
            for clone in stale_clones:
                Path(clone.file_path).unlink(missing_ok=True)
                db.delete(clone)
            db.commit()

            completed_runs = db.scalars(
                select(Run)
                .where(Run.user_id.in_(managed_user_ids))
                .where(Run.status == RunStatus.COMPLETED)
            ).all()
            base_source_path = Path(base_net.file_path)
            cloned = 0
            for run in completed_runs:
                user_dir = settings.networks_path / str(run.user_id)
                user_dir.mkdir(parents=True, exist_ok=True)
                target_path = user_dir / f"base_s_50_2050__{run.job_id}.nc"
                if not target_path.exists():
                    os.link(base_source_path, target_path)
                db.add(
                    Network(
                        user_id=run.user_id,
                        source_run_id=run.job_id,
                        filename="base_s_50_2050.nc",
                        file_path=str(target_path),
                        file_size=base_net.file_size,
                        file_hash=base_net.file_hash,
                        dimensions=base_net.dimensions,
                        components_count=base_net.components_count,
                        name=base_net.name,
                        meta=base_net.meta,
                        facets=base_net.facets,
                        reports=base_net.reports,
                        topology_svg=base_net.topology_svg,
                        visibility=run.visibility,
                        is_external=False,
                        created_at=run.completed_at or run.created_at,
                    )
                )
                cloned += 1
            db.commit()
            click.echo(f"Cloned base network into {cloned} completed run(s)")

    click.echo(f"\nSeed complete: {imported}/{len(nc_files)} network(s) imported")


if __name__ == "__main__":
    main()
