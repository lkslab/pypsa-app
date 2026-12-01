"""Fetch the trees pinned in `pins.toml` into this checkout (`make deps`).

Each pin is a path, a url and a sha. A pin with `manifest` instead takes its
url and sha from that model manifest's workflow `repository` and `pinned_ref`,
so the manifest stays the one pin. Every path ends up a shallow git checkout, detached
at its sha:

    python3 scripts/fetch_pins.py                                 # every pin
    python3 scripts/fetch_pins.py --only workflows/pypsa-eur
    python3 scripts/fetch_pins.py --reference workflows/pypsa-eur=~/src/pypsa-eur

A path already at its sha is left alone. A path with local changes, or a
non-empty directory that is not a git checkout, is refused. `--reference`
borrows the objects of a local clone that already has the sha (through git
alternates), so nothing goes over the network. `GH_TOKEN`, when set,
authenticates https fetches from github.com; it travels in the environment,
never in argv or `.git/config`.

Stdlib only, so it runs before `uv sync`.
"""

from __future__ import annotations

import argparse
import base64
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PINS_FILE = "pins.toml"


@dataclass(frozen=True)
class Pin:
    path: str
    url: str
    sha: str


class PinError(Exception):
    """A pin that cannot be read or fetched; the message names the path."""


def _manifest_scalar(text: str, key: str, manifest: str) -> str:
    """`key` of the manifest's `workflow:` block (stdlib only, no YAML parser)."""
    block = re.search(
        r"^workflow:[ \t]*\n((?:[ \t]+.*\n|[ \t]*\n)*)", text, re.MULTILINE
    )
    match = block and re.search(
        rf"^[ \t]+{key}:\s*['\"]?([^'\"\s#]+)", block.group(1), re.MULTILINE
    )
    if not match:
        msg = f"{manifest}: no `{key}` in the `workflow` block"
        raise PinError(msg)
    return match.group(1)


def read_pins(root: Path) -> list[Pin]:
    """Every pin of `root/pins.toml`, manifest-sourced ones resolved."""
    data = tomllib.loads((root / PINS_FILE).read_text())
    pins = []
    for entry in data.get("pin", []):
        path = entry["path"]
        if "manifest" in entry:
            text = (root / entry["manifest"]).read_text()
            url = _manifest_scalar(text, "repository", entry["manifest"])
            sha = _manifest_scalar(text, "pinned_ref", entry["manifest"])
        else:
            url, sha = entry["url"], entry["sha"]
        pins.append(Pin(path, url, sha))
    return pins


def git_env(environ: dict[str, str]) -> dict[str, str]:
    """`environ`, plus a github.com auth header when `GH_TOKEN` is set.

    Appended after any `GIT_CONFIG_COUNT` entries already present.
    """
    env = dict(environ)
    token = env.get("GH_TOKEN")
    if not token:
        return env
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    n = int(env.get("GIT_CONFIG_COUNT") or 0)
    env[f"GIT_CONFIG_KEY_{n}"] = "http.https://github.com/.extraheader"
    env[f"GIT_CONFIG_VALUE_{n}"] = f"Authorization: Basic {basic}"
    env["GIT_CONFIG_COUNT"] = str(n + 1)
    return env


def _git(
    args: list[str], cwd: Path, env: dict[str, str], *, check: bool = True
) -> subprocess.CompletedProcess[str]:
    proc = subprocess.run(  # noqa: S603 fixed argv
        ["git", *args],  # noqa: S607 git from PATH
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        msg = f"git {' '.join(args)}: {proc.stderr.strip()}"
        raise PinError(msg)
    return proc


def _is_checkout(dest: Path, env: dict[str, str]) -> bool:
    """Whether `dest` is the top of its own git checkout, not inside another."""
    if not (dest / ".git").exists():
        return False
    top = _git(["rev-parse", "--show-toplevel"], dest, env, check=False)
    return top.returncode == 0 and Path(top.stdout.strip()).resolve() == dest.resolve()


def _has_commit(repo: Path, sha: str, env: dict[str, str]) -> bool:
    probe = _git(["cat-file", "-e", f"{sha}^{{commit}}"], repo, env, check=False)
    return probe.returncode == 0


def fetch_pin(
    root: Path, pin: Pin, env: dict[str, str], reference: Path | None = None
) -> str:
    """Bring `pin.path` to `pin.sha` and return what happened, in one word."""
    dest = root / pin.path
    fresh = False
    if _is_checkout(dest, env):
        head = _git(["rev-parse", "--verify", "-q", "HEAD"], dest, env, check=False)
        if head.stdout.strip() == pin.sha:
            return "unchanged"
        fresh = head.returncode != 0  # an empty repo left by a failed first fetch
        if _git(["status", "--porcelain"], dest, env).stdout.strip():
            msg = f"{pin.path}: has local changes, refusing to move it"
            raise PinError(msg)
    elif dest.exists() and any(dest.iterdir()):
        msg = f"{pin.path}: not empty and not a git checkout, refusing"
        raise PinError(msg)
    else:
        dest.mkdir(parents=True, exist_ok=True)
        _git(["init", "-q"], dest, env)
        fresh = True

    if _git(["remote", "get-url", "origin"], dest, env, check=False).returncode:
        _git(["remote", "add", "origin", pin.url], dest, env)
    else:
        _git(["remote", "set-url", "origin", pin.url], dest, env)

    how = "fetched"
    if not _has_commit(dest, pin.sha, env):
        if reference is not None and _has_commit(reference, pin.sha, env):
            common = _git(
                ["rev-parse", "--path-format=absolute", "--git-common-dir"],
                reference,
                env,
            ).stdout.strip()
            alternates = (
                dest
                / _git(
                    ["rev-parse", "--git-path", "objects/info/alternates"], dest, env
                ).stdout.strip()
            )
            alternates.parent.mkdir(parents=True, exist_ok=True)
            with alternates.open("a") as fh:
                fh.write(f"{Path(common) / 'objects'}\n")
            how = "referenced"
        else:
            # A full clone stays full: --depth would graft the new commit.
            shallow = (
                fresh
                or _git(
                    ["rev-parse", "--is-shallow-repository"], dest, env
                ).stdout.strip()
                == "true"
            )
            depth = ["--depth", "1"] if shallow else []
            _git(["fetch", "-q", *depth, "origin", pin.sha], dest, env)
    _git(["checkout", "-q", "--detach", pin.sha], dest, env)
    return how


def _parse_reference(value: str) -> tuple[str, Path]:
    path, sep, ref = value.partition("=")
    if not sep or not path or not ref:
        msg = f"expected <path>=<dir>, got {value!r}"
        raise argparse.ArgumentTypeError(msg)
    return path.strip("/"), Path(ref).expanduser()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=REPO, help="repo root")
    parser.add_argument(
        "--only", action="append", default=[], metavar="PATH", help="only this pin"
    )
    parser.add_argument(
        "--reference",
        action="append",
        default=[],
        type=_parse_reference,
        metavar="PATH=DIR",
        help="take PATH's objects from the local clone DIR when it has the sha",
    )
    args = parser.parse_args(argv)

    pins = read_pins(args.root)
    known = {p.path for p in pins}
    only = {p.strip("/") for p in args.only}
    references = dict(args.reference)
    for path in sorted((only | set(references)) - known):
        parser.error(f"{path} is not a pin in {PINS_FILE}")

    env = git_env(dict(os.environ))
    failed = False
    for pin in pins:
        if only and pin.path not in only:
            continue
        try:
            how = fetch_pin(args.root, pin, env, references.get(pin.path))
        except PinError as exc:
            print(f"error: {exc}", file=sys.stderr)  # noqa: T201 CLI output
            failed = True
            continue
        print(f"{pin.path}: {how} at {pin.sha[:10]}")  # noqa: T201 CLI output
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
