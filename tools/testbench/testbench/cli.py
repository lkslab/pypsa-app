"""testbench - the umbrella CLI for `evals`, `serve` and `up`."""

from __future__ import annotations

import argparse
import sys
from typing import TYPE_CHECKING

from pydantic import ValidationError

from testbench.config import BenchConfig
from testbench.evals.cli import add_subcommands, run_evals
from testbench.launch import serve, up

if TYPE_CHECKING:
    from testbench.client import AppClient
    from testbench.evals.sim import SimUser
    from testbench.launch import Server


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="testbench", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    add_subcommands(subparsers)

    serve_parser = subparsers.add_parser("serve", help="run the receiver alone")
    serve_parser.add_argument("--host", default=None, help="overrides TESTBENCH_HOST")
    serve_parser.add_argument(
        "--port", type=int, default=None, help="overrides TESTBENCH_PORT"
    )

    up_parser = subparsers.add_parser(
        "up", help="launch the app alongside the receiver"
    )
    up_parser.add_argument("--host", default=None, help="overrides TESTBENCH_HOST")
    up_parser.add_argument(
        "--port", type=int, default=None, help="overrides TESTBENCH_PORT"
    )
    up_parser.add_argument(
        "app_args",
        nargs=argparse.REMAINDER,
        help="args passed verbatim to TESTBENCH_APP_COMMAND",
    )

    return parser


def _load_config(args: argparse.Namespace) -> BenchConfig | None:
    """The config, with `--host`/`--port` overriding TESTBENCH_HOST/TESTBENCH_PORT when
    given; or None with a message already on stderr."""
    try:
        if args.host is not None and args.port is not None:
            return BenchConfig(host=args.host, port=args.port)
        if args.host is not None:
            return BenchConfig(host=args.host)
        if args.port is not None:
            return BenchConfig(port=args.port)
        return BenchConfig()
    except ValidationError as exc:
        print(f"config error: {exc}", file=sys.stderr)  # noqa: T201 - reported to the operator
        return None


def _strip_separator(app_args: list[str]) -> list[str]:
    """Drops the leading `--` argparse.REMAINDER leaves in place, if present."""
    if app_args and app_args[0] == "--":
        return app_args[1:]
    return app_args


def main(
    argv: list[str] | None = None,
    *,
    client: AppClient | None = None,
    sim: SimUser | None = None,
    server: Server = serve,
) -> int:
    args = _build_parser().parse_args(argv)
    if args.command == "evals":
        return run_evals(args, client=client, sim=sim)
    if args.command == "serve":
        config = _load_config(args)
        if config is None:
            return 2
        server(config)
        return 0
    if args.command == "up":
        config = _load_config(args)
        if config is None:
            return 2
        return up(config, _strip_separator(args.app_args), server=server)
    msg = f"unknown command {args.command!r}"
    raise AssertionError(msg)


if __name__ == "__main__":
    sys.exit(main())
