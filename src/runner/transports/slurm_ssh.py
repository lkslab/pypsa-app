"""`SlurmSshTransport`: a slurm-ssh login node as a runner `Transport`.

Hub-side paths map onto the workdir's mirror, `<remote_root>/<basename>-<digest>`.
`stage` pushes with rsync, every other verb is one ssh command.
"""

from __future__ import annotations

import asyncio
import fnmatch
import hashlib
import logging
import math
import os
import posixpath
import re
import shlex
import shutil
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Literal

import yaml
from pydantic import BaseModel

from runner import control
from runner.contentstore import DIGEST_PATTERN
from runner.errors import TransportError
from runner.mirrorfiles import FetchOutcome, FetchRequest, MirrorEntry
from runner.transport import CommandResult, Transport
from runner.transports.cache_dedup import dedup_command, parse_report
from runner.transports.mirror_hashes import (
    HashResolution,
    Listed,
    parse_memo,
    parse_pointers,
)
from runner.transports.sacct import SACCT_FIELDS, parse_sacct
from runner.transports.ssh import DEFAULT_RUN_TIMEOUT, PROBE_TIMEOUT

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from runner.contentstore import Store
    from runner.models import JobCreate, UsageSample
    from runner.transports.ssh import SshSession

__all__ = [
    "INDEX_EXCLUDES",
    "PULL_EXCLUDES",
    "REASON_PROFILE_INVALID",
    "REASON_PROFILE_MISSING",
    "SYNC_EXCLUDES",
    "SYSTEM_PROFILE_ROOT",
    "CollectResult",
    "MirrorRules",
    "ProfileError",
    "ProfileResources",
    "SlurmSshTransport",
    "parse_profile_resources",
]

logger = logging.getLogger(__name__)

# Never mirrored either way. The app adds its record suffix via `sync_excludes`.
SYNC_EXCLUDES: tuple[str, ...] = (
    "/.pixi/",
    f"/{control.APP_DIR}/",
    "/.snakemake/conda/",
    "/.snakemake/conda-archive/",
    "/.snakemake/locks/",
    "/.snakemake/shadow/",
    "/.snakemake/auxiliary/",
    "/.snakemake/iocache/",
    "/.snakemake/source_cache/",
    "/.snakemake/singularity/",
    "/.snakemake/storage/",
    "/.snakemake/log/",
)

# The push carries `.git` for cluster-side git, the pull never brings it back.
PULL_EXCLUDES: tuple[str, ...] = (*SYNC_EXCLUDES, "/.git")

# What `index` leaves out besides the app's own `sync_excludes`: the engines' dirs.
INDEX_EXCLUDES: tuple[str, ...] = (*PULL_EXCLUDES, "/.snakemake/", "/.pixi/")

_MEMO_FILE = "index-memo.tsv"
_TODO_FILE = "index-todo"
_OUTPUT_CACHE = ".cache/output-cache"
# The dedup pass's pointer tree, beside the engine's directory.
_CACHE_INDEX = ".cache/index"
_CACHE_OBJECTS = ".cache/objects"
_CACHE_MEMO = ".cache/pypsa-app-hashes.tsv"
_INDEX_TIMEOUT = 600.0
_FETCH_TIMEOUT = 3600.0
_PROGRESS_INTERVAL = 1.0


def _tree_size(root: Path) -> int:
    """Total bytes of the files under `root`, rsync temporaries included."""
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                continue
    return total


async def _poll_size(root: Path, on_progress: Callable[[int], None]) -> None:
    """Report the size under `root` every second until cancelled."""
    while True:
        await asyncio.sleep(_PROGRESS_INTERVAL)
        on_progress(await asyncio.to_thread(_tree_size, root))


_HASH_BATCH = 16
_NO_MIRROR_EXIT = 3
_RSYNC_PARTIAL_EXITS = (0, 23, 24)
_SHA_LINE = re.compile(
    rf"^(?P<digest>{DIGEST_PATTERN}) [ *](?P<path>[^\n]+)\n", re.MULTILINE
)
# find -printf formats: every path with its target's type, size and mtime, then
# the symlinks with their own target.
_ALL_FORMAT = r"%y\0%s\0%T@\0%p\0"
_LINK_FORMAT = r"%l\0%p\0"
_SECTION_END = "--"

REASON_PROFILE_MISSING = (
    "Snakemake profile {name!r} not found on {host}: create"
    " ~/.config/snakemake/{name}/config.yaml under the cluster account,"
    " for example:\n"
    "executor: slurm\n"
    "jobs: 50\n"
    "default-resources:\n"
    "  - slurm_partition=<partition>\n"
    "  - slurm_account=<account>"
)
REASON_PROFILE_INVALID = (
    "Snakemake profile {name!r} on {host} is not a valid YAML mapping: fix its"
    " config.v8+.yaml or config.yaml"
)

# Where Snakemake looks after the user's config dir; tests point it elsewhere.
SYSTEM_PROFILE_ROOT = "/etc/xdg/snakemake"
# Snakemake >= 8 reads the v8+ file in preference to `config.yaml`.
_PROFILE_FILES = ("config.v8+.yaml", "config.yaml")
_PROFILE_MISSING_EXIT = 3

_PUSH_TIMEOUT = 3600.0
# Propose walks the tree, then deliver is capped at 900 seconds by the script.
_DELIVER_TIMEOUT = 3600.0
_PULL_TIMEOUT = 3600.0
_SKIPPED_PATH_RE = re.compile(r"^(?P<path>.+) is newer$", re.MULTILINE)
# An `--itemize-changes` line for a file the pull transferred.
_WRITTEN_PATH_RE = re.compile(r"^>f\S* (?P<path>[^\n]+)\n", re.MULTILINE)
_BOOTSTRAP_TIMEOUT = 600.0
_FAILURE_TAIL = 2000
# `timeout` exits 124 on expiry. 137 is any SIGKILL, an OOM kill included.
_TIMEOUT_EXIT = 124
_KILL_AFTER = 30
_SSH_MARGIN = 60.0
_SINFO_TIMEOUT = 15.0
# How long a job's `sacct` answer is reused.
SACCT_INTERVAL = 120.0

_RESOURCE_KEYS = {"slurm_partition": "partition", "slurm_account": "account"}
_BARE_WORD = re.compile(r"[A-Za-z0-9_.-]+")
_QUOTED = re.compile(r"""(['"])(.*)\1""", re.DOTALL)


class ProfileError(RuntimeError):
    """A missing or unparsable Snakemake profile, `str(exc)` is the prose."""


@dataclass(frozen=True)
class ProfileResources:
    """The Slurm partition and account a profile's `default-resources` name."""

    partition: str | None
    account: str | None


@dataclass(frozen=True)
class MirrorRules:
    """What the app knows about a workdir that the push must honour."""

    # Root-anchored dirs the cluster owns: protected on push, excluded on pull.
    retrieved_roots: tuple[str, ...] = ()
    # Root-anchored, rsync-escaped hub paths under those roots the push never carries.
    ignored_paths: tuple[str, ...] = ()


ProposalState = Literal["delivered", "pending", "none"]


class CollectResult(BaseModel):
    """What `collect` brought back, `skipped_paths` the newer hub files."""

    skipped_paths: list[str] = []


def _literal(value: object) -> str | None:
    """Return `value` when it is a bare word or a quoted literal, else None."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    text = str(value).strip()
    quoted = _QUOTED.fullmatch(text)
    if quoted:
        text = quoted.group(2)
        return text or None
    return text if _BARE_WORD.fullmatch(text) else None


def parse_profile_resources(text: str) -> ProfileResources:
    """Partition and account from a profile's YAML, `ProfileError` if not a mapping."""
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        msg = "not valid YAML"
        raise ProfileError(msg) from exc
    if not isinstance(doc, dict):
        msg = "not a YAML mapping"
        raise ProfileError(msg)
    raw = doc.get("default-resources", doc.get("default_resources"))
    pairs: dict[str, object] = {}
    if isinstance(raw, dict):
        pairs = {str(k): v for k, v in raw.items()}
    elif isinstance(raw, list):
        for item in raw:
            if isinstance(item, str) and "=" in item:
                key, _, value = item.partition("=")
                pairs[key.strip()] = value
    found: dict[str, str | None] = {"partition": None, "account": None}
    for key, field in _RESOURCE_KEYS.items():
        if key in pairs:
            found[field] = _literal(pairs[key])
    return ProfileResources(partition=found["partition"], account=found["account"])


def _find_test(pattern: str) -> str:
    """The `find` test for an rsync exclude `pattern`."""
    body = pattern.rstrip("/")
    if pattern.startswith("/"):
        return f"-path {shlex.quote('.' + body)}"
    if "/" in body:
        return f"-path {shlex.quote('*/' + body)}"
    return f"-name {shlex.quote(body)}"


def _find_script(excludes: Sequence[str]) -> str:
    """One shell command listing a mirror (cwd) minus `excludes`, see `_ALL_FORMAT`."""
    prune = "\\( " + " -o ".join(_find_test(p) for p in excludes) + " \\) -prune -o"
    everything = f"find -L . -mindepth 1 {prune} -printf {shlex.quote(_ALL_FORMAT)}"
    links = f"find . -mindepth 1 {prune} -type l -printf {shlex.quote(_LINK_FORMAT)}"
    return f"{everything}; printf -- '{_SECTION_END}\\0'; {links}"


def _parse_listing(stdout: str) -> list[Listed]:
    """The `find` output as records, dangling links and special files dropped."""
    fields = stdout.split("\0")
    records: list[Listed] = []
    i = 0
    while i + 3 < len(fields) and fields[i] != _SECTION_END:
        kind, size, mtime, path = fields[i : i + 4]
        records.append(Listed(path.removeprefix("./"), kind, size, mtime))
        i += 4
    targets: dict[str, str] = {}
    i += 1
    while i + 1 < len(fields):
        targets[fields[i + 1].removeprefix("./")] = fields[i]
        i += 2
    listed: list[Listed] = []
    for rec in records:
        rec.link_target = targets.get(rec.path)
        if rec.kind in {"f", "d"}:
            listed.append(rec)
    return listed


def _safe_relative(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith("/") and ".." not in parts


def _protect(pattern: str) -> str:
    """`pattern` as an rsync protect rule, a `dir/` covering its contents too."""
    return f"{pattern.rstrip('/')}/***" if pattern.endswith("/") else pattern


def _escape_pattern(path: str) -> str:
    """`path` as an rsync pattern matching only itself, as the backend's does."""
    if not any(char in path for char in "*?["):
        return path
    return re.sub(r"([\\*?\[])", r"\\\1", path)


def _dangling_link_patterns(
    workdir: str, skip: Sequence[str] = (), excludes: Sequence[str] = ()
) -> list[str]:
    """Root-anchored patterns for dangling links the push must not read, as `--copy-
    unsafe-links` exits 23 on them."""
    out: list[str] = []
    for here, dirs, names in os.walk(workdir):
        rel_here = Path(here).relative_to(workdir)
        dirs[:] = [
            d
            for d in dirs
            if d != ".git"
            and f"/{_escape_pattern((rel_here / d).as_posix())}" not in skip
            and not any(fnmatch.fnmatchcase(d, p.strip("/")) for p in excludes)
        ]
        for name in (*names, *dirs):
            path = Path(here, name)
            if not path.is_symlink() or path.exists():
                continue
            target = path.readlink()
            if not target.is_absolute():
                inside = os.path.normpath(Path(here) / target)
                if not os.path.relpath(inside, workdir).startswith(".."):
                    continue
            rel = path.relative_to(workdir).as_posix()
            out.append("/" + _escape_pattern(rel))
    return out


def _write_exclude_file(patterns: Sequence[str]) -> Path:
    """`patterns` in a temp file for `--exclude-from`, the caller unlinks it."""
    with tempfile.NamedTemporaryFile("w", suffix=".exclude", delete=False) as handle:
        handle.write("".join(f"{pattern}\n" for pattern in patterns))
    return Path(handle.name)


class SlurmSshTransport(Transport):
    """Runs, files and signals on one slurm login node, over one `SshSession`."""

    def __init__(  # noqa: PLR0913 every knob is a distinct deployment setting
        self,
        session: SshSession,
        *,
        remote_root: str,
        profile: str,
        launch_timeout: float = 10.0,
        rules: Callable[[str], MirrorRules] | None = None,
        roots: Callable[[str], tuple[str, ...]] | None = None,
        sync_excludes: Sequence[str] = (),
        links: Callable[[str], Sequence[str]] | None = None,
        push_links: Callable[[str], Sequence[str]] | None = None,
    ) -> None:
        self._session = session
        self._configured_root = remote_root
        self._profile = profile
        self._launch_timeout = launch_timeout
        self._rules = rules
        self._roots = roots
        self._sync_excludes = tuple(sync_excludes)
        self._links = links
        # The store links stage skips, `links` when absent. The rest go as content.
        self._push_links = push_links
        # The login node's $HOME, fetched once for every ~-rooted path.
        self._home: str | None = None
        self._usage_memo: dict[str, tuple[float, list[UsageSample]]] = {}

    @property
    def session(self) -> SshSession:
        """The ssh session every command of this transport runs over."""
        return self._session

    async def resolve_home(self) -> str:
        """The login node's `$HOME`, fetched once."""
        if self._home is None:
            result = await self._session.run('printf %s "$HOME"', check=False)
            home = result.stdout.strip() if result.exit_status == 0 else ""
            if not home:
                msg = (
                    "could not resolve the home directory on "
                    f"{self._session.target.host}"
                )
                raise TransportError(msg)
            self._home = home
        return self._home

    async def remote_root(self) -> str:
        """The configured `remote_root`, its `~` resolved on the login node."""
        if not self._configured_root.startswith("~"):
            return self._configured_root
        return f"{await self.resolve_home()}{self._configured_root[1:]}"

    async def mirror(self, workdir: str) -> str:
        """The mirrored copy of `workdir` on the login node."""
        workdir = str(PurePosixPath(workdir))
        digest = hashlib.sha256(workdir.encode()).hexdigest()[:8]
        return f"{await self.remote_root()}/{PurePosixPath(workdir).name}-{digest}"

    async def _remote(self, path: str) -> str:
        """`path` on the login node: `~` resolved, a hub path under its mirror."""
        if path.startswith("~"):
            mapped = f"{await self.resolve_home()}{path[1:]}"
        else:
            split = control.split_app_path(path)
            if split is None:
                mapped = path
            else:
                workdir, rel = split
                mapped = f"{await self.mirror(workdir)}/{rel}"
        root = await self.remote_root()
        if (
            ".." in PurePosixPath(mapped).parts
            or not posixpath.isabs(mapped)
            or control.contained_path(root, mapped) is None
        ):
            msg = "path outside the remote root"
            raise TransportError(msg)
        return mapped

    async def target_path(self, path: str) -> str:
        return await self._remote(path)

    async def run(
        self,
        cmd: str,
        *,
        cwd: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109 passed through to the session
    ) -> CommandResult:
        if cwd is not None:
            cmd = f"cd {shlex.quote(await self.mirror(cwd))} && {cmd}"
        return await self._session.run(
            cmd,
            check=False,
            timeout=DEFAULT_RUN_TIMEOUT if timeout is None else timeout,
        )

    async def spawn_detached(
        self,
        script: str,
        *,
        job_id: str,  # noqa: ARG002 the pid file is this transport's handle
        workdir: str,
        max_duration: float | None = None,  # noqa: ARG002 slurm enforces its own limits
    ) -> None:
        mirror = await self.mirror(workdir)
        remote_script = await self._remote(script)
        await self._session.run(
            f"cd {shlex.quote(mirror)} && setsid -f bash "
            f"{shlex.quote(remote_script)} </dev/null >/dev/null 2>&1"
        )

    async def write_file(
        self,
        path: str,
        content: str,
        *,
        executable: bool = False,
        private: bool = False,
    ) -> None:
        target = await self._remote(path)
        remote = shlex.quote(target)
        parent = shlex.quote(posixpath.dirname(target))
        if private:
            command = (
                f"mkdir -p {parent} && rm -f {remote} && (umask 077; cat > {remote})"
            )
        else:
            command = f"mkdir -p {parent} && cat > {remote}"
        if executable:
            command += f" && chmod 755 {remote}"
        await self._session.run(command, stdin=content.encode())

    async def read_range(self, path: str, offset: int, limit: int) -> bytes:
        return await self._session.read_range(await self._remote(path), offset, limit)

    async def file_size(self, path: str) -> int | None:
        return await self._session.file_size(await self._remote(path))

    async def list_dir(self, path: str) -> list[str]:
        result = await self._session.run(
            f"find {shlex.quote(await self._remote(path))} -mindepth 1 -maxdepth 1 "
            "-printf '%f\\n' 2>/dev/null",
            check=False,
        )
        if result.exit_status != 0:
            return []
        return [line for line in result.stdout.splitlines() if line]

    async def age(self, path: str) -> float | None:
        return await self.remote_age(await self._remote(path))

    async def remote_age(self, remote: str) -> float | None:
        """`age` of a path already on the login node, never mapped as a hub path."""
        result = await self._session.run(
            f"stat -c %Y {shlex.quote(remote)} 2>/dev/null && date +%s",
            check=False,
        )
        if result.exit_status != 0:
            return None
        modified, now = result.stdout.split()
        return float(int(now) - int(modified))

    async def is_alive(self, job_id: str, workdir: str) -> bool:
        ctl = await self._remote(str(control.control_dir(workdir, job_id)))
        pid = shlex.quote(f"{ctl}/{control.PID_FILE}")
        marker = shlex.quote(f"{ctl}/{control.RUN_SCRIPT}")
        result = await self._session.run(
            f"if [ -s {pid} ]; then kill -0 -- -$(cat {pid}) 2>/dev/null; "
            f"else m=$(stat -c %Y {marker} 2>/dev/null) || exit 1; "
            f"[ $(( $(date +%s) - m )) -lt {math.ceil(self._launch_timeout)} ]; fi",
            check=False,
        )
        return result.exit_status == 0

    async def terminate(
        self, job_id: str, workdir: str, *, force: bool = False
    ) -> bool:
        mirror = await self.mirror(workdir)
        pid_path = await self._remote(
            str(control.control_file(workdir, job_id, control.PID_FILE))
        )
        spec_user = self._session.target.user
        user = '"$USER"' if spec_user is None else shlex.quote(spec_user)
        signal_name = "KILL" if force else "TERM"
        result = await self._session.run(
            f"squeue --user={user} --noheader --format='%i %Z' | "
            # Slurm records the resolved WorkDir, so a symlinked remote_root
            # (zecm's /scratch -> /beegfs/scratch) only matches once resolved.
            f"awk -v d=\"$(readlink -f {shlex.quote(mirror)})\" '$2==d {{print $1}}' | "
            "xargs -r scancel; "
            f"kill -{signal_name} -- -$(cat {shlex.quote(pid_path)}) 2>/dev/null",
            check=False,
        )
        return result.exit_status == 0

    async def usage(
        self, job_id: str, workdir: str, *, final: bool = False
    ) -> list[UsageSample]:
        """The run's allocations from `sacct`, named by the scheduler's WorkDir."""
        memo = self._usage_memo.get(job_id)
        now = time.monotonic()
        if not final and memo is not None and now - memo[0] < SACCT_INTERVAL:
            return memo[1]
        mirror = await self.mirror(workdir)
        marker = await self._remote(
            str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        )
        spec_user = self._session.target.user
        user = '"$USER"' if spec_user is None else shlex.quote(spec_user)
        # No launch marker means no jobs, so the mirror's other runs are not billed.
        result = await self._session.run(
            f"readlink -f {shlex.quote(mirror)}; "
            f"m=$(stat -c %Y {shlex.quote(marker)} 2>/dev/null) || exit 0; "
            f"sacct --user={user} "
            "--starttime=$(date -d @$m +%Y-%m-%dT%H:%M:%S 2>/dev/null "
            "|| date -r $m +%Y-%m-%dT%H:%M:%S) "
            f"-X -n -P -o {SACCT_FIELDS}",
            check=False,
        )
        if result.exit_status != 0:
            logger.warning(
                "sacct failed for job %s: %s",
                job_id,
                result.stderr.strip(),
            )
            return []
        resolved, _, text = result.stdout.partition("\n")
        samples = parse_sacct(text, resolved.strip())
        self._usage_memo[job_id] = (now, samples)
        return samples

    async def release(self, job_id: str, workdir: str) -> None:
        """A login-node run holds nothing to release."""

    async def remove_tree(self, path: str) -> None:
        await self._session.run(f"rm -rf {shlex.quote(await self._remote(path))}")

    async def probe(self) -> str | None:
        for command, timeout in (("true", PROBE_TIMEOUT), ("sinfo", _SINFO_TIMEOUT)):
            try:
                result = await self._session.run(command, timeout=timeout, check=False)
            except TransportError as exc:
                logger.warning(
                    "%s probe failed for slurm backend %s",
                    command,
                    self._session.target.name,
                    exc_info=True,
                )
                return str(exc)
            if result.exit_status != 0:
                return result.stderr.strip() or f"{command} failed"
        return None

    async def stage(self, job_id: str, workdir: str, spec: JobCreate) -> None:
        """Push `workdir` onto its mirror, `--delete` included."""
        mirror = await self.mirror(workdir)
        rctl = await self._remote(str(control.control_dir(workdir, job_id)))
        # The push excludes `.pypsa-app/`, and GNU rsync creates only the
        # destination's last path segment, so the control dir is made here.
        await self._session.run(f"mkdir -p {shlex.quote(mirror)} {shlex.quote(rctl)}")
        if spec.site_store is not None:
            # The cluster materialises the project itself, nothing is pushed.
            return
        rules = (
            MirrorRules()
            if self._rules is None
            else await asyncio.to_thread(self._rules, workdir)
        )
        args = [
            "-a",
            "--delete",
            # Absolute links go as their referent, git's relative ones stay.
            "--copy-unsafe-links",
            *[f"--exclude={p}" for p in (*SYNC_EXCLUDES, *self._sync_excludes)],
            # Protect, not exclude: hub files still push, but `--delete`
            # keeps what the cluster made under paths that never pull back.
            *[f"--filter=P {_protect(p)}" for p in spec.keep],
            # Retrieved roots are dirs, protect their contents when the hub has one too.
            *[
                f"--filter=P {_protect(p.rstrip('/') + '/')}"
                for p in rules.retrieved_roots
            ],
        ]
        patterns = (
            *rules.ignored_paths,
            *await self._link_patterns(workdir, push=True),
            *await asyncio.to_thread(
                _dangling_link_patterns,
                workdir,
                rules.ignored_paths,
                (*SYNC_EXCLUDES, *self._sync_excludes),
            ),
        )
        exclude_from = _write_exclude_file(patterns) if patterns else None
        try:
            if exclude_from is not None:
                args.append(f"--exclude-from={exclude_from}")
            args += [f"{workdir}/", f"{self._session.target.login}:{mirror}/"]
            await self._session.rsync(args, timeout=_PUSH_TIMEOUT)
        finally:
            if exclude_from is not None:
                exclude_from.unlink(missing_ok=True)

    async def deliver_proposal(self, job_id: str, workdir: str) -> ProposalState:
        """Run the run's `proposal.sh` once and report where its proposal stands.

        `none` when the script is absent, Snakemake never ran. `delivered` when
        `delivered.json` exists, `pending` while only `proposal.json` does.
        """
        rctl = await self._remote(str(control.control_dir(workdir, job_id)))
        script = shlex.quote(f"{rctl}/{control.PROPOSAL_SCRIPT}")
        delivered = shlex.quote(f"{rctl}/{control.DELIVERED_FILE}")
        state = await self._session.run(
            f"if [ ! -e {script} ]; then echo none; "
            f"elif [ -e {delivered} ]; then echo delivered; else echo run; fi",
            check=False,
            timeout=DEFAULT_RUN_TIMEOUT,
        )
        answer = state.stdout.strip()
        if answer in ("none", "delivered"):
            return answer  # type: ignore[return-value]
        await self._session.run(f"bash {script}", check=False, timeout=_DELIVER_TIMEOUT)
        landed = await self._session.run(
            f"[ -e {delivered} ]", check=False, timeout=DEFAULT_RUN_TIMEOUT
        )
        return "delivered" if landed.exit_status == 0 else "pending"

    async def _link_patterns(
        self, workdir: str, *, push: bool = False
    ) -> Sequence[str]:
        """The hub's store links as rsync patterns, never pushed nor overwritten."""
        links = self._push_links if push and self._push_links else self._links
        if links is None:
            return ()
        return await asyncio.to_thread(links, workdir)

    async def _retrieved_roots(self, workdir: str) -> tuple[str, ...]:
        """The cluster-owned roots, from `roots` or else from `rules`."""
        if self._roots is not None:
            return await asyncio.to_thread(self._roots, workdir)
        if self._rules is None:
            return ()
        return (await asyncio.to_thread(self._rules, workdir)).retrieved_roots

    async def collect(
        self, job_id: str, workdir: str, pull: list[str] | None
    ) -> CollectResult:
        """Pull the mirror's outputs into the hub workdir without `--delete`.

        Empty when `job_id` never reached the mirror, `pull` narrows the transfer.
        """
        mirror = await self.mirror(workdir)
        marker = await self._remote(
            str(control.control_file(workdir, job_id, control.RUN_SCRIPT))
        )
        if await self._session.file_size(marker) is None:
            return CollectResult()
        retrieved = await self._retrieved_roots(workdir)
        args = [
            "-a",
            "--update",
            "--itemize-changes",
            "-vv",
            "--copy-links",
            *[f"--exclude={p}" for p in (*PULL_EXCLUDES, *self._sync_excludes)],
            *[f"--exclude={p}" for p in retrieved],
        ]
        if pull is not None:
            args += [
                "--prune-empty-dirs",
                "--include=*/",
                *[f"--include={p}" for p in pull],
                "--exclude=*",
            ]
        args += [f"{self._session.target.login}:{mirror}/", f"{workdir}/"]
        links = await self._link_patterns(workdir)
        exclude_from = _write_exclude_file(links) if links else None
        try:
            if exclude_from is not None:
                args.insert(0, f"--exclude-from={exclude_from}")
            result = await self._session.rsync(args, timeout=_PULL_TIMEOUT)
        finally:
            if exclude_from is not None:
                exclude_from.unlink(missing_ok=True)
        skipped = _SKIPPED_PATH_RE.findall(result.stdout)
        written = set(_WRITTEN_PATH_RE.findall(result.stdout))
        await self._restore_symlink_mtimes(mirror, workdir, written, retrieved)
        return CollectResult(skipped_paths=skipped)

    @property
    def shares_storage(self) -> bool:
        return False

    async def index(self, workdir: str, *, hash_budget: float) -> list[MirrorEntry]:
        """List the mirror with sizes, kinds and as many hashes as the budget allows."""
        mirror = await self.mirror(workdir)
        excludes = (*INDEX_EXCLUDES, *self._sync_excludes)
        found = await self._session.run(
            f"cd {shlex.quote(mirror)} || exit {_NO_MIRROR_EXIT}; "
            f"{{ {_find_script(excludes)}; }}",
            check=False,
            timeout=_INDEX_TIMEOUT,
        )
        if found.exit_status == _NO_MIRROR_EXIT:
            msg = f"the mirror {mirror} is missing on the cluster"
            raise TransportError(msg)
        listed = _parse_listing(found.stdout)
        started = time.monotonic()
        await self._dedup_cache(hash_budget)
        remaining = max(0.0, hash_budget - (time.monotonic() - started))
        hashes = await self._hashes(workdir, mirror, listed, remaining)
        return [
            MirrorEntry(
                path=rec.path,
                kind=(
                    "dir"
                    if rec.kind == "d" and rec.link_target is None
                    else "symlink"
                    if rec.link_target is not None
                    else "file"
                ),
                size=None if rec.kind == "d" else int(rec.size),
                mtime=float(rec.mtime),
                hash=hashes.get(rec.path),
                link_target=rec.link_target,
            )
            for rec in sorted(listed, key=lambda r: r.path)
        ]

    async def _dedup_cache(self, budget: float) -> None:
        """Run the output cache's dedup pass within `budget`, a failure only logged."""
        if budget <= 0:
            return
        cache_root = posixpath.dirname(f"{await self.remote_root()}/{_OUTPUT_CACHE}")
        try:
            result = await self._session.run(
                dedup_command(cache_root, budget),
                check=False,
                timeout=budget + _SSH_MARGIN,
            )
        except TransportError:
            logger.warning("the output cache dedup pass failed", exc_info=True)
            return
        report = parse_report(result.stdout)
        if result.exit_status not in {0, _TIMEOUT_EXIT}:
            logger.warning(
                "the output cache dedup pass exited %s: %s, after %s",
                result.exit_status,
                result.stderr.strip()[-_FAILURE_TAIL:],
                report,
            )
        elif report.skip_reason is not None:
            logger.warning(
                "skipped the output cache dedup pass: %s", report.skip_reason
            )
        else:
            logger.info("output cache dedup pass: %s", report)

    async def _hashes(
        self, workdir: str, mirror: str, listed: list[Listed], hash_budget: float
    ) -> dict[str, str]:
        """Hash by path for every file of `listed`, from the memos and `sha256sum`.

        A failed step costs hashes, never the index.
        """
        files = [rec for rec in listed if rec.kind == "f"]
        if not files:
            return {}
        dir_links = {
            rec.path: rec.link_target
            for rec in listed
            if rec.kind == "d" and rec.link_target is not None
        }
        try:
            return await self._hash_files(
                workdir, mirror, files, dir_links, hash_budget
            )
        except TransportError:
            logger.warning("hashing the mirror of %s failed", workdir, exc_info=True)
            return {}

    async def _hash_files(
        self,
        workdir: str,
        mirror: str,
        files: list[Listed],
        dir_links: dict[str, str],
        hash_budget: float,
    ) -> dict[str, str]:
        """Hashes from blob links, then pointers, then the memos, then `sha256sum`."""
        root = await self.remote_root()
        cache_root = f"{root}/{_OUTPUT_CACHE}/"
        memo_path = f"{workdir}/{control.APP_DIR}/{_MEMO_FILE}"
        cache_memo_path = f"{root}/{_CACHE_MEMO}"
        read = await self._session.run(
            f"cat {shlex.quote(await self._remote(memo_path))} 2>/dev/null; "
            f"printf '\\0'; cat {shlex.quote(cache_memo_path)} 2>/dev/null",
            check=False,
        )
        own_text, _, cache_text = read.stdout.partition("\0")
        resolution = HashResolution(
            files,
            dir_links,
            mirror=mirror,
            cache_root=cache_root,
            objects_root=f"{root}/{_CACHE_OBJECTS}",
            own=parse_memo(own_text),
            cache=parse_memo(cache_text),
        )
        pointers = await self._read_pointers(resolution.pointers_wanted())
        todo = resolution.to_hash(pointers)
        digests: dict[str, str] = {}
        if todo and hash_budget > 0:
            digests = await self._sha256sum(workdir, mirror, todo, hash_budget)
        settled = resolution.settle(digests)
        await self._write_memo(memo_path, own_text, settled.own_memo)
        await self._write_memo(cache_memo_path, cache_text, settled.cache_memo)
        return settled.hashes

    async def _read_pointers(self, rels: set[str]) -> dict[str, tuple[str, int]]:
        """The dedup pass's pointers for the cache paths `rels` that have one."""
        if not rels:
            return {}
        index = f"{await self.remote_root()}/{_CACHE_INDEX}"
        script = (
            'for p; do [ -f "$p" ] && c=$(cat "$p") && '
            'printf \'%s\\0%s\\0\' "$p" "$c"; done'
        )
        result = await self._session.run(
            f"cd {shlex.quote(index)} 2>/dev/null || exit 0; "
            f"xargs -0 sh -c {shlex.quote(script)} sh",
            stdin="".join(f"./{rel}\0" for rel in sorted(rels)).encode(),
            check=False,
        )
        return parse_pointers(result.stdout)

    async def _write_memo(self, path: str, old: str, text: str) -> None:
        """Replace the memo at `path` with `text` atomically, when it changed."""
        if text == old:
            return
        tmp = f"{path}.{uuid.uuid4().hex}.tmp"
        await self.write_file(tmp, text)
        remote = shlex.quote(await self._remote(tmp))
        dest = shlex.quote(await self._remote(path))
        await self._session.run(
            f"mv -f {remote} {dest} || {{ rm -f {remote}; false; }}"
        )

    async def _sha256sum(
        self, workdir: str, mirror: str, recs: list[Listed], hash_budget: float
    ) -> dict[str, str]:
        """Hashes by path for what finishes within `hash_budget` seconds."""
        todo_path = f"{workdir}/{control.APP_DIR}/{_TODO_FILE}"
        await self.write_file(todo_path, "".join(f"./{r.path}\0" for r in recs))
        remote_todo = shlex.quote(await self._remote(todo_path))
        result = await self._session.run(
            f"cd {shlex.quote(mirror)} && timeout {hash_budget} sh -c "
            f"'xargs -0 -n {_HASH_BATCH} sha256sum < \"$0\"' {remote_todo}; "
            f"rm -f {remote_todo}",
            check=False,
            timeout=hash_budget + _SSH_MARGIN,
        )
        return {
            m["path"].removeprefix("./"): m["digest"]
            for m in _SHA_LINE.finditer(result.stdout)
        }

    async def fetch(
        self,
        workdir: str,
        requests: list[FetchRequest],
        store: Store,
        *,
        on_progress: Callable[[int], None] | None = None,
        discard_mismatch: bool = False,
    ) -> list[FetchOutcome]:
        """Pull `requests` into `store`, a path gone from the mirror gets no digest.

        `on_progress` gets the bytes under the scratch `data/` once a second
        while rsync runs, and a last time with the final size. With
        `discard_mismatch`, a file hashing differently from a known hash is
        dropped unstored and its outcome has `stored=False`.
        """
        if not requests:
            return []
        mirror = await self.mirror(workdir)
        wanted = [r.path for r in requests if _safe_relative(r.path)]
        scratch_root = store.tmp_dir()
        scratch_root.mkdir(parents=True, exist_ok=True)
        scratch = scratch_root / uuid.uuid4().hex
        data = scratch / "data"
        try:
            data.mkdir(parents=True)
            if wanted:
                listing = scratch / "files"
                listing.write_text("".join(f"{p}\0" for p in wanted))
                poller = (
                    asyncio.create_task(_poll_size(data, on_progress))
                    if on_progress is not None
                    else None
                )
                try:
                    result = await self._session.rsync(
                        [
                            "-a",
                            "--copy-links",
                            "--from0",
                            f"--files-from={listing}",
                            f"{self._session.target.login}:{mirror}/",
                            f"{data}/",
                        ],
                        timeout=_FETCH_TIMEOUT,
                        check=False,
                    )
                finally:
                    if poller is not None:
                        poller.cancel()
                        await asyncio.gather(poller, return_exceptions=True)
                if on_progress is not None:
                    on_progress(await asyncio.to_thread(_tree_size, data))
                if result.exit_status not in _RSYNC_PARTIAL_EXITS:
                    msg = (
                        result.stderr.strip() or f"rsync failed ({result.exit_status})"
                    )
                    raise TransportError(msg)
            outcomes = []
            for req in requests:
                arrived = data / req.path
                digest = None
                stored = True
                if _safe_relative(req.path) and arrived.is_file():
                    expect = req.hash if discard_mismatch else None
                    digest = await asyncio.to_thread(
                        store.put, arrived, move=True, expect=expect
                    )
                    stored = expect is None or digest == expect
                outcomes.append(
                    FetchOutcome(
                        path=req.path,
                        digest=digest,
                        expected=req.hash,
                        stored=stored,
                    )
                )
            return outcomes
        finally:
            await asyncio.to_thread(shutil.rmtree, scratch, True)  # noqa: FBT003

    async def _restore_symlink_mtimes(
        self,
        mirror: str,
        workdir: str,
        written: set[str],
        retrieved: tuple[str, ...],
    ) -> None:
        """Restore cache symlinks' own mtime, which `--copy-links` replaced."""
        roots = [f"{mirror}{root.rstrip('/')}/*" for root in retrieved]
        prunes = "".join(f"-not -path {shlex.quote(r)} " for r in roots)
        command = (
            f"find {shlex.quote(mirror)} -type l "
            "-not -path '*/.snakemake/*' "
            f"-not -path '*/{control.APP_DIR}/*' "
            f"-not -path '*/.pixi/*' {prunes}-printf '%P\\t%T@\\n'"
        )
        # `find` exits non-zero on an unreadable entry but still lists the rest,
        # and a failed listing only costs the mtimes, never the pull.
        result = await self._session.run(command, timeout=_PULL_TIMEOUT, check=False)
        hub = await asyncio.to_thread(Path(workdir).resolve)
        for line in result.stdout.splitlines():
            rel_path, sep, raw_mtime = line.partition("\t")
            # Only files this pull wrote: a skipped or up-to-date hub copy keeps
            # its own mtime.
            if not sep or rel_path not in written:
                continue
            target = Path(workdir) / rel_path
            if (
                target.is_file()
                and not target.is_symlink()
                and target.resolve().is_relative_to(hub)
            ):
                mtime = float(raw_mtime)
                await asyncio.to_thread(os.utime, target, (mtime, mtime))

    async def workdir_relative(self, workdir: str, path: str) -> str | None:
        """`path` relative to the mirror, also via a symlink-resolved prefix."""
        mirror = await self.mirror(workdir)
        resolved = control.contained_path(mirror, path)
        if resolved is not None:
            return posixpath.relpath(resolved, posixpath.normpath(mirror))
        if not posixpath.isabs(path) or ".." in PurePosixPath(path).parts:
            return None
        segment = PurePosixPath(mirror).name
        parts = PurePosixPath(path).parts
        for index, part in enumerate(parts):
            if part == segment and index + 1 < len(parts):
                return PurePosixPath(*parts[index + 1 :]).as_posix()
        return None

    async def read_workdir_tail(
        self, workdir: str, path: str, limit: int
    ) -> str | None:
        """The last `limit` bytes of a regular file under the workdir's mirror."""
        resolved = control.contained_path(await self.mirror(workdir), path)
        if resolved is None:
            return None
        size = await self._session.file_size(resolved)
        if size is None:
            return None
        raw = await self._session.read_range(resolved, max(0, size - limit), limit)
        return raw.decode("utf-8", errors="replace")

    async def resolve_profile(self) -> ProfileResources:
        """Find the Snakemake profile on the login node and read its resources."""
        name = shlex.quote(self._profile)
        files = " ".join(shlex.quote(f) for f in _PROFILE_FILES)
        result = await self._session.run(
            'for d in "${XDG_CONFIG_HOME:-$HOME/.config}"/snakemake/'
            f"{name} {shlex.quote(SYSTEM_PROFILE_ROOT)}/{name}; do "
            f'for f in {files}; do if [ -f "$d/$f" ]; then '
            'cat "$d/$f"; exit 0; fi; done; '
            "done; exit 3",
            check=False,
        )
        host = self._session.target.host
        if result.exit_status == _PROFILE_MISSING_EXIT:
            raise ProfileError(
                REASON_PROFILE_MISSING.format(name=self._profile, host=host)
            )
        if result.exit_status != 0:
            msg = result.stderr.strip() or "slurm profile probe failed"
            raise TransportError(msg)
        try:
            return parse_profile_resources(result.stdout)
        except ProfileError as exc:
            raise ProfileError(
                REASON_PROFILE_INVALID.format(name=self._profile, host=host)
            ) from exc
