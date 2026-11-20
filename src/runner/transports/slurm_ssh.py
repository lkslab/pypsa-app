"""`SlurmSshTransport`: a slurm-ssh login node as a runner `Transport`.

Hub-side paths map onto the workdir's mirror, `<remote_root>/<basename>-<digest>`.
`stage` pushes with rsync, every other verb is one ssh command.
"""

from __future__ import annotations

import asyncio
import hashlib
import io
import logging
import math
import os
import posixpath
import re
import shlex
import shutil
import tarfile
import tempfile
import time
import uuid
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import yaml
from pydantic import BaseModel

from runner import control
from runner.contentstore import DIGEST_PATTERN, is_digest
from runner.envstore import (
    DEADLINE_GRACE,
    DEFAULT_INSTALL_TIMEOUT,
    POLL_INTERVAL,
    EnvRef,
)
from runner.errors import EnvBusyError, EnvInstallError, NoLockfileError, TransportError
from runner.mirrorfiles import FetchOutcome, FetchRequest, MirrorEntry
from runner.pixi import (
    ENV_READY_FILE,
    LOCK_FILES,
    PIXI_RELEASE_BASE,
    PIXI_VERSION,
    REASON_NO_LOCKFILE,
    env_files,
    lock_hash,
)
from runner.transport import CommandResult, Transport
from runner.transports.cache_dedup import dedup_command, parse_report
from runner.transports.ssh import DEFAULT_RUN_TIMEOUT, PROBE_TIMEOUT

if TYPE_CHECKING:
    from collections.abc import Callable, Sequence

    from runner.contentstore import Store
    from runner.models import JobCreate
    from runner.transports.ssh import SshSession

__all__ = [
    "INDEX_EXCLUDES",
    "PULL_EXCLUDES",
    "REASON_PIXI_BOOTSTRAP_FAILED",
    "REASON_PROFILE_INVALID",
    "REASON_PROFILE_MISSING",
    "SYNC_EXCLUDES",
    "SYSTEM_PROFILE_ROOT",
    "CollectResult",
    "MirrorRules",
    "ProfileError",
    "ProfileResources",
    "SlurmSshTransport",
    "install_srun_args",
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

REASON_PIXI_BOOTSTRAP_FAILED = (
    "pixi {version} could not be installed under the cluster account"
)

# Where Snakemake looks after the user's config dir; tests point it elsewhere.
SYSTEM_PROFILE_ROOT = "/etc/xdg/snakemake"
# Snakemake >= 8 reads the v8+ file in preference to `config.yaml`.
_PROFILE_FILES = ("config.v8+.yaml", "config.yaml")
_PROFILE_MISSING_EXIT = 3

_PUSH_TIMEOUT = 3600.0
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


@dataclass(frozen=True)
class _Memo:
    """One memoised hash with the size and mtime it was taken at."""

    size: str
    mtime: str
    digest: str


def _parse_memo(text: str) -> dict[str, _Memo]:
    memo: dict[str, _Memo] = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) == 4 and is_digest(parts[3]):  # noqa: PLR2004 path, size, mtime, hash
            memo[parts[0]] = _Memo(parts[1], parts[2], parts[3])
    return memo


def _render_memo(memo: dict[str, _Memo]) -> str:
    return "".join(
        f"{key}\t{m.size}\t{m.mtime}\t{m.digest}\n"
        for key, m in sorted(memo.items())
        if "\t" not in key and "\n" not in key
    )


@dataclass
class _Listed:
    """One `find` record before it becomes a `MirrorEntry`."""

    path: str
    kind: str
    size: str
    mtime: str
    link_target: str | None = None


def _parse_listing(stdout: str) -> list[_Listed]:
    """The `find` output as records, dangling links and special files dropped."""
    fields = stdout.split("\0")
    records: list[_Listed] = []
    i = 0
    while i + 3 < len(fields) and fields[i] != _SECTION_END:
        kind, size, mtime, path = fields[i : i + 4]
        records.append(_Listed(path.removeprefix("./"), kind, size, mtime))
        i += 4
    targets: dict[str, str] = {}
    i += 1
    while i + 1 < len(fields):
        targets[fields[i + 1].removeprefix("./")] = fields[i]
        i += 2
    listed: list[_Listed] = []
    for rec in records:
        rec.link_target = targets.get(rec.path)
        if rec.kind in {"f", "d"}:
            listed.append(rec)
    return listed


def _cache_rel(
    rec: _Listed, mirror: str, cache_root: str, dir_links: dict[str, str]
) -> str | None:
    """`rec`'s path inside the output cache, or None when it resolves elsewhere.

    A link resolves by its own target, any other file by its nearest symlinked
    ancestor directory in the listing.
    """
    if rec.link_target is not None:
        base, target, rest = rec.path, rec.link_target, ""
    else:
        base = posixpath.dirname(rec.path)
        while base and base not in dir_links:
            base = posixpath.dirname(base)
        if not base:
            return None
        target, rest = dir_links[base], rec.path[len(base) + 1 :]
    resolved = posixpath.normpath(
        posixpath.join(mirror, posixpath.dirname(base), target, rest)
    )
    return (
        resolved.removeprefix(cache_root) if resolved.startswith(cache_root) else None
    )


def _blob_digest(rec: _Listed, mirror: str, objects_root: str) -> str | None:
    """The hash `rec` links to as `<objects_root>/<aa>/<hash>`, else None.

    The listed size is the blob's own, so the link's name is its content hash.
    """
    if rec.link_target is None or not rec.size.isdigit():
        return None
    resolved = posixpath.normpath(
        posixpath.join(mirror, posixpath.dirname(rec.path), rec.link_target)
    )
    shard_dir, digest = posixpath.split(resolved)
    parent, shard = posixpath.split(shard_dir)
    if parent != objects_root or not is_digest(digest) or shard != digest[:2]:
        return None
    return digest


def _parse_pointers(stdout: str) -> dict[str, tuple[str, int]]:
    """Hash and size by cache path from `path\\0content\\0` pairs, bad ones dropped."""
    fields = stdout.split("\0")
    pointers: dict[str, tuple[str, int]] = {}
    for path, content in zip(fields[0:-1:2], fields[1::2], strict=False):
        digest, _, size = content.strip().partition(" ")
        if is_digest(digest) and size.isdigit():
            pointers[path.removeprefix("./")] = (digest, int(size))
    return pointers


def _safe_relative(path: str) -> bool:
    parts = PurePosixPath(path).parts
    return bool(parts) and not path.startswith("/") and ".." not in parts


def _protect(pattern: str) -> str:
    """`pattern` as an rsync protect rule, a `dir/` covering its contents too."""
    return f"{pattern.rstrip('/')}/***" if pattern.endswith("/") else pattern


def _write_exclude_file(patterns: Sequence[str]) -> Path:
    """`patterns` in a temp file for `--exclude-from`, the caller unlinks it."""
    with tempfile.NamedTemporaryFile("w", suffix=".exclude", delete=False) as handle:
        handle.write("".join(f"{pattern}\n" for pattern in patterns))
    return Path(handle.name)


def install_srun_args(resources: ProfileResources) -> list[str]:
    """The `srun` arguments of the environment install job."""
    args = ["--ntasks=1", "--cpus-per-task=2", "--time=60", "--job-name=pypsa-app-env"]
    if resources.partition:
        args.append(f"--partition={resources.partition}")
    if resources.account:
        args.append(f"--account={resources.account}")
    return args


def _refuse_symlinked_locks(workdir: Path) -> None:
    """Raise `EnvInstallError` when a hub env file is a symlink."""
    for name in LOCK_FILES:
        if (workdir / name).is_symlink():
            msg = f"{name} in the workflow is a symlink; refusing to install from it"
            raise EnvInstallError(msg)
    env_files(workdir)  # refuses a symlink under a path dependency


def _env_tar(workdir: Path) -> bytes:
    """An uncompressed tar of the workdir's env files."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in env_files(workdir):
            tar.add(workdir / name, arcname=name, recursive=False)
    return buf.getvalue()


def _bootstrap_script(pixi: str, version: str, release_base: str) -> str:
    """The shell that makes `pixi` the pinned version, downloading it if not."""
    q_pixi = shlex.quote(pixi)
    base = shlex.quote(release_base.rstrip("/"))
    return f"""\
PIXI={q_pixi}
WANT_VERSION={shlex.quote(version)}
if [ "$("$PIXI" --version 2>/dev/null)" != "pixi $WANT_VERSION" ]; then
    case "$(uname -m)" in
        x86_64) PIXI_ARCH=x86_64 ;;
        aarch64|arm64) PIXI_ARCH=aarch64 ;;
        *) echo "unsupported machine type: $(uname -m)" >&2; exit 1 ;;
    esac
    PIXI_BIN_DIR=$(dirname "$PIXI")
    mkdir -p "$PIXI_BIN_DIR" || exit 1
    PIXI_TMP=$(mktemp -d "$PIXI_BIN_DIR/.pixi-download.XXXXXX") || exit 1
    if curl -fsSL -o "$PIXI_TMP/pixi.tar.gz" \\
            {base}/v"$WANT_VERSION"/pixi-"$PIXI_ARCH"-unknown-linux-musl.tar.gz \\
        && tar -xzf "$PIXI_TMP/pixi.tar.gz" -C "$PIXI_TMP" pixi \\
        && chmod 755 "$PIXI_TMP/pixi" \\
        && mv -f "$PIXI_TMP/pixi" "$PIXI"; then
        rm -rf "$PIXI_TMP"
    else
        rm -rf "$PIXI_TMP"
        exit 1
    fi
    [ "$("$PIXI" --version 2>/dev/null)" = "pixi $WANT_VERSION" ] || exit 1
fi
"""


class SlurmSshTransport(Transport):
    """Runs, files and signals on one slurm login node, over one `SshSession`."""

    def __init__(  # noqa: PLR0913 every knob is a distinct deployment setting
        self,
        session: SshSession,
        *,
        remote_root: str,
        profile: str,
        pixi_cache_dir: str | None = None,
        launch_timeout: float = 10.0,
        install_timeout: int = DEFAULT_INSTALL_TIMEOUT,
        rules: Callable[[str], MirrorRules] | None = None,
        roots: Callable[[str], tuple[str, ...]] | None = None,
        sync_excludes: Sequence[str] = (),
        links: Callable[[str], Sequence[str]] | None = None,
        pixi_version: str = PIXI_VERSION,
        release_base: str = PIXI_RELEASE_BASE,
    ) -> None:
        self._session = session
        self._configured_root = remote_root
        self._profile = profile
        self._pixi_cache_dir = pixi_cache_dir
        self._launch_timeout = launch_timeout
        self._install_timeout = install_timeout
        self._rules = rules
        self._roots = roots
        self._sync_excludes = tuple(sync_excludes)
        self._links = links
        self._pixi_version = pixi_version
        self._release_base = release_base
        # The login node's $HOME, fetched once for every ~-rooted path.
        self._home: str | None = None

    async def _resolve_home(self) -> str:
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
        return f"{await self._resolve_home()}{self._configured_root[1:]}"

    async def mirror(self, workdir: str) -> str:
        """The mirrored copy of `workdir` on the login node."""
        workdir = str(PurePosixPath(workdir))
        digest = hashlib.sha256(workdir.encode()).hexdigest()[:8]
        return f"{await self.remote_root()}/{PurePosixPath(workdir).name}-{digest}"

    async def pixi_path(self) -> str:
        """Where the bootstrapped pixi lives on the cluster."""
        return f"{await self.remote_root()}/.pixi/bin/pixi"

    async def _remote(self, path: str) -> str:
        """`path` on the login node: `~` resolved, a hub path under its mirror."""
        if path.startswith("~"):
            mapped = f"{await self._resolve_home()}{path[1:]}"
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
        return await self._remote_age(await self._remote(path))

    async def _remote_age(self, remote: str) -> float | None:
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
        rules = (
            MirrorRules()
            if self._rules is None
            else await asyncio.to_thread(self._rules, workdir)
        )
        args = [
            "-a",
            "--delete",
            *[f"--exclude={p}" for p in (*SYNC_EXCLUDES, *self._sync_excludes)],
            # Protect, not exclude: hub files still push, but `--delete`
            # keeps what the cluster made under paths that never pull back.
            *[f"--filter=P {_protect(p)}" for p in spec.keep],
            *[f"--filter=P {_protect(p)}" for p in rules.retrieved_roots],
        ]
        patterns = (*rules.ignored_paths, *await self._link_patterns(workdir))
        exclude_from = _write_exclude_file(patterns) if patterns else None
        try:
            if exclude_from is not None:
                args.append(f"--exclude-from={exclude_from}")
            args += [f"{workdir}/", f"{self._session.target.login}:{mirror}/"]
            await self._session.rsync(args, timeout=_PUSH_TIMEOUT)
        finally:
            if exclude_from is not None:
                exclude_from.unlink(missing_ok=True)

    async def _link_patterns(self, workdir: str) -> Sequence[str]:
        """The hub's store links as rsync patterns, never pushed nor overwritten."""
        if self._links is None:
            return ()
        return await asyncio.to_thread(self._links, workdir)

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
        self, workdir: str, mirror: str, listed: list[_Listed], hash_budget: float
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
        files: list[_Listed],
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
        own, cache = _parse_memo(own_text), _parse_memo(cache_text)
        objects_root = f"{root}/{_CACHE_OBJECTS}"
        found = {
            rec.path: digest
            for rec in files
            if (digest := _blob_digest(rec, mirror, objects_root)) is not None
        }
        files = [rec for rec in files if rec.path not in found]
        cache_rels: dict[str, str] = {}
        for rec in files:
            rel = _cache_rel(rec, mirror, cache_root, dir_links)
            if rel is not None:
                cache_rels[rec.path] = rel
        pointers = await self._read_pointers(set(cache_rels.values()))

        def key_of(rec: _Listed) -> tuple[str, bool]:
            """The memo key of `rec`, and whether it is a cache-key one."""
            rel = cache_rels.get(rec.path)
            return (rec.path, False) if rel is None else (rel, True)

        for rec in files:
            pointer = pointers.get(cache_rels.get(rec.path, ""))
            if pointer is not None and str(pointer[1]) == rec.size:
                found[rec.path] = pointer[0]
        rest = [rec for rec in files if rec.path not in found]
        todo: dict[tuple[str, bool], _Listed] = {}
        for rec in rest:
            key, cached = key_of(rec)
            hit = (cache if cached else own).get(key)
            if hit is not None and (hit.size, hit.mtime) == (rec.size, rec.mtime):
                found[rec.path] = hit.digest
            else:
                todo.setdefault((key, cached), rec)
        if todo and hash_budget > 0:
            done = await self._sha256sum(
                workdir, mirror, list(todo.values()), hash_budget
            )
            for (key, cached), rec in todo.items():
                digest = done.get(rec.path)
                if digest is not None:
                    (cache if cached else own)[key] = _Memo(rec.size, rec.mtime, digest)
        for rec in rest:
            key, cached = key_of(rec)
            memo = (cache if cached else own).get(key)
            if memo is not None and (memo.size, memo.mtime) == (rec.size, rec.mtime):
                found[rec.path] = memo.digest
        current = {rec.path for rec in files}
        await self._write_memo(
            memo_path,
            own_text,
            _render_memo({k: m for k, m in own.items() if k in current}),
        )
        await self._write_memo(cache_memo_path, cache_text, _render_memo(cache))
        return found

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
        return _parse_pointers(result.stdout)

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
        self, workdir: str, mirror: str, recs: list[_Listed], hash_budget: float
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

    async def _bootstrap_pixi(self) -> None:
        msg = REASON_PIXI_BOOTSTRAP_FAILED.format(version=self._pixi_version)
        # An ssh failure or timeout raises `TransportError`, which is retried.
        result = await self._session.run(
            _bootstrap_script(
                await self.pixi_path(), self._pixi_version, self._release_base
            ),
            check=False,
            timeout=_BOOTSTRAP_TIMEOUT,
        )
        if result.exit_status != 0:
            logger.warning("pixi bootstrap failed: %s", result.stderr.strip())
            raise EnvInstallError(msg)

    async def ensure_env(self, workdir: str) -> EnvRef:
        """The environment for `workdir`'s lock files, installed once per hash."""
        source = Path(workdir)
        await asyncio.to_thread(_refuse_symlinked_locks, source)
        digest = await asyncio.to_thread(lock_hash, source)
        if digest is None:
            raise NoLockfileError(REASON_NO_LOCKFILE)
        resources = await self.resolve_profile()
        await self._bootstrap_pixi()
        envs = f"{await self.remote_root()}/envs"
        env_dir = f"{envs}/{digest}"
        ready = f"{env_dir}/{ENV_READY_FILE}"
        lock = f"{envs}/{digest}.lock"
        manifest = "pixi.toml" if (source / "pixi.toml").is_file() else "pyproject.toml"
        ref = EnvRef(hash=digest, manifest_path=f"{env_dir}/{manifest}")

        if await self._session.file_size(ready) is not None:
            return ref
        await self._session.run(f"mkdir -p {shlex.quote(envs)}")
        limit = self._install_timeout + DEADLINE_GRACE
        token = uuid.uuid4().hex
        deadline = time.monotonic() + limit
        while time.monotonic() < deadline:
            if await self._take_lock(lock, token):
                try:
                    if await self._session.file_size(ready) is None:
                        await self._install(
                            source, env_dir, ready, digest, resources, (lock, token)
                        )
                finally:
                    await self._session.run(
                        f"{_owns(lock, token)} && rm -rf {shlex.quote(lock)}",
                        check=False,
                    )
                return ref
            if await self._session.file_size(ready) is not None:
                return ref
            held = await self._remote_age(lock)
            if (
                held is not None
                and held > limit
                and await self._reclaim_stale(lock, limit, token)
            ):
                continue
            await asyncio.sleep(POLL_INTERVAL)
        msg = "another install of this environment did not finish in time"
        raise EnvBusyError(msg)

    async def _take_lock(self, lock: str, token: str) -> bool:
        """`mkdir` the lock directory and stamp it with `token`, false when held."""
        q_lock = shlex.quote(lock)
        result = await self._session.run(
            f"mkdir {q_lock} 2>/dev/null && printf %s {shlex.quote(token)} "
            f"> {shlex.quote(lock + '/owner')}",
            check=False,
        )
        return result.exit_status == 0

    async def _reclaim_stale(self, lock: str, limit: float, token: str) -> bool:
        """Move a lock older than `limit` aside and delete it, `mv` taking it once."""
        q_lock = shlex.quote(lock)
        stale = shlex.quote(f"{lock}.stale.{token}")
        result = await self._session.run(
            f"[ $(( $(date +%s) - $(stat -c %Y {q_lock}) )) -ge {math.ceil(limit)} ]"
            f" && mv {q_lock} {stale} && rm -rf {stale}",
            check=False,
        )
        return result.exit_status == 0

    async def _install(
        self,
        source: Path,
        env_dir: str,
        ready: str,
        digest: str,
        resources: ProfileResources,
        owner: tuple[str, str],
    ) -> None:
        try:
            await self._run_install(source, env_dir, ready, digest, resources, owner)
        except BaseException:
            # Only while the lock is still ours: after a reclaim the directory
            # belongs to the new owner's install.
            await asyncio.shield(
                self._session.run(
                    f"{_owns(*owner)} && rm -rf {shlex.quote(env_dir)}", check=False
                )
            )
            raise

    async def _run_install(
        self,
        source: Path,
        env_dir: str,
        ready: str,
        digest: str,
        resources: ProfileResources,
        owner: tuple[str, str],
    ) -> None:
        if self._pixi_cache_dir is None:
            cache = f"{await self.remote_root()}/.cache/pixi"
        elif self._pixi_cache_dir.startswith("~"):
            cache = f"{await self._resolve_home()}{self._pixi_cache_dir[1:]}"
        else:
            cache = self._pixi_cache_dir
        q_env = shlex.quote(env_dir)
        await self._session.run(
            f"rm -rf {q_env} && mkdir -p {q_env} {shlex.quote(cache)} "
            f"&& tar -xf - -C {q_env}",
            stdin=await asyncio.to_thread(_env_tar, source),
        )
        srun = " ".join(shlex.quote(a) for a in install_srun_args(resources))
        pixi = shlex.quote(await self.pixi_path())
        seconds = math.ceil(self._install_timeout)
        # `timeout` bounds the cluster side too: killing the local ssh alone
        # would leave `srun pixi install` running in the directory.
        result = await self._session.run(
            f"cd {q_env} && timeout --kill-after={_KILL_AFTER} {seconds} "
            f"srun {srun} env PIXI_CACHE_DIR={shlex.quote(cache)} {pixi} "
            "install --locked",
            check=False,
            timeout=seconds + _KILL_AFTER + _SSH_MARGIN,
        )
        if result.exit_status == _TIMEOUT_EXIT:
            msg = (
                "pixi install --locked failed for the workflow environment "
                f"(timed out after {self._install_timeout} s)"
            )
            raise EnvInstallError(msg)
        if result.exit_status != 0:
            tail = (result.stderr + result.stdout)[-_FAILURE_TAIL:].strip()
            logger.warning(
                "pixi install failed: %s",
                tail,
                extra={"workdir": str(source), "env_hash": digest},
            )
            msg = (
                "pixi install --locked failed for the workflow environment "
                f"(exit {result.exit_status})"
            )
            raise EnvInstallError(msg)
        marked = await self._session.run(
            f"{_owns(*owner)} && cat > {shlex.quote(ready)}",
            check=False,
            stdin=digest.encode(),
        )
        if marked.exit_status != 0:
            msg = "the environment install lock was reclaimed by another install"
            raise EnvBusyError(msg)


def _owns(lock: str, token: str) -> str:
    """A shell test that is true while `token` still owns the `lock` directory."""
    owner = shlex.quote(f"{lock}/owner")
    return f'[ "$(cat {owner} 2>/dev/null)" = {shlex.quote(token)} ]'
