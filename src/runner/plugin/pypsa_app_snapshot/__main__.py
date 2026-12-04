"""`python -m pypsa_app_snapshot materialise|propose|deliver`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from .client import HttpStore, StoreError
from .gitbundle import GitError
from .site import deliver, materialise_site, propose


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="pypsa_app_snapshot")
    parser.add_argument("command", choices=["materialise", "propose", "deliver"])
    parser.add_argument("--workdir", type=Path)
    parser.add_argument("--tier", type=Path, required=True)
    parser.add_argument("--control", type=Path)
    parser.add_argument("--host", default="")
    parser.add_argument("--token-file", type=Path)
    parser.add_argument("--project", default="")
    parser.add_argument("--run-id", default="")
    parser.add_argument("--exclude", action="append", default=[])
    parser.add_argument("--lazy", action="append", default=[])
    return parser


def _token(path: Path | None) -> str:
    try:
        return path.read_text().strip() if path else ""
    except FileNotFoundError:
        return ""


def _store(args: argparse.Namespace) -> HttpStore:
    """The hub client, failing loudly when the run's token file is gone."""
    _need(args, "host", "project")
    token = _token(args.token_file)
    if not token:
        msg = "no token"
        raise StoreError(msg)
    return HttpStore(args.host, token, args.project)


def _need(args: argparse.Namespace, *names: str) -> None:
    for name in names:
        if not getattr(args, name):
            msg = f"--{name.replace('_', '-')} is required"
            raise SystemExit(msg)


def _run(args: argparse.Namespace) -> int:
    if args.command == "deliver":
        _need(args, "control")
        deliver(args.control, args.tier, _store(args))
    elif args.command == "materialise":
        _need(args, "workdir")
        materialise_site(args.workdir, args.tier, _store(args), lazy=args.lazy)
    else:
        _need(args, "workdir", "control", "project", "run_id")
        propose(
            args.workdir,
            args.tier,
            args.control,
            run_id=args.run_id,
            project_id=args.project,
            exclude=args.exclude,
        )
    return 0


def main(argv: list[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        return _run(args)
    except SystemExit as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)  # noqa: T201
        return 1
    except (StoreError, GitError, OSError, ValueError) as exc:
        print(f"{args.command}: {exc}", file=sys.stderr)  # noqa: T201
        return 1


if __name__ == "__main__":
    sys.exit(main())
