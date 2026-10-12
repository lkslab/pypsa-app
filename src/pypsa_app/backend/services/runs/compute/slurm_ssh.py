"""`SlurmSshComputeBackend`: `ComputeBackend` for a `slurm-ssh` row.

`create` resolves the cluster account's Snakemake profile over ssh before
anything is pushed, and the wrapper's setup fragment
(`slurm_env.build_env_setup`) bootstraps pixi and installs the environment
before snakemake runs with `--profile`.

Every run's control files are staged locally in the hub workdir's own
`.pypsa-app/runs/<job_id>/` (`hctl`), then the workdir, less the hub's
gitignored copies of a catalog workflow's retrieved inputs, is mirrored to
`<remote_root>/<workdir basename>-<digest>` on the cluster's login node
(`mirror`), the digest a hash of the hub path so same-named checkouts never
collide, and
`hctl` is pushed on top of it into the mirror's own control directory
(`rctl`), all over one `SshSession`. The shared wrapper (`build_wrapper_script`,
with a heartbeat) runs detached on the login node. `status`/`tail`/`cancel`
derive everything from `rctl`'s control files and the login node's own clock,
never from a live process handle this process holds. `collect` pulls the
mirror's outputs back into the hub workdir with `rsync --update` (hub wins
any conflict), leaving a catalog workflow's retrieved inputs on the cluster,
then restores the mirror's own cache symlinks' mtimes onto
their dereferenced hub copies.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import posixpath
import re
import shlex
import shutil
import stat
import tempfile
import time
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any

from pypsa_app.backend.kernel.layout import escape_pattern
from pypsa_app.backend.process.command import run_git
from pypsa_app.backend.services.runs.compute import (
    JOB_LOG_DIRS,
    CollectResult,
    ComputeError,
    JobNotFoundError,
    contained_path,
    job_log_matches,
    require_valid_job_id,
    require_valid_workdir,
    valid_external_jobid,
)
from pypsa_app.backend.services.runs.compute.slurm_env import (
    ProfileParseError,
    ProfileResources,
    build_env_setup,
    env_install_srun_args,
    env_marker_path,
    parse_profile_resources,
    pixi_binary_path,
)
from pypsa_app.backend.services.runs.compute.ssh import (
    PROBE_TIMEOUT,
    SSH_TRANSPORT_FAILURE_EXIT,
    SshSession,
)
from pypsa_app.backend.workflows.profile import profile_for_url
from runner import control
from runner.models import HealthResponse, JobStatusResponse, TailResponse
from runner.pixi import PIXI_RELEASE_BASE, PIXI_VERSION
from runner.plugin import DEPLOYED_PLUGIN_PATH, plugin_source
from runner.snakemake_args import SnakemakeArgsError, merge, parse, render
from runner.wrapper import build_wrapper_script

if TYPE_CHECKING:
    from pypsa_app.backend.services.runs.backends_file import SlurmSshBackendSpec
    from runner.control import Stream
    from runner.models import JobCreate, JobState

__all__ = [
    "HEARTBEAT_INTERVAL",
    "HEARTBEAT_STALE",
    "PULL_EXCLUDES",
    "PUSH_EXCLUDES",
    "REASON_PROFILE_INVALID",
    "REASON_PROFILE_MISSING",
    "SYNC_EXCLUDES",
    "SlurmSshComputeBackend",
]

logger = logging.getLogger(__name__)

# Shared by push and pull, so a run's control state, caches and locks never
# mirror. Root-anchored except `*.record/`: converted records are hub-side
# state at any depth, rebuilt from the pulled sources.
SYNC_EXCLUDES: tuple[str, ...] = (
    "*.record/",
    "/.pixi/",
    "/.pypsa-app/",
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
PUSH_EXCLUDES: tuple[str, ...] = SYNC_EXCLUDES
# The push carries `.git` for cluster-side git, the pull never brings it back.
PULL_EXCLUDES: tuple[str, ...] = (*SYNC_EXCLUDES, "/.git")


def _configfile_includes(configfile: str | None) -> list[str]:
    """rsync rules that carry an app-owned configfile's directory to the mirror.

    The push excludes `.pypsa-app/`, yet a study submission's config and the
    scenarios file beside it live there. First match wins, so these go ahead
    of the excludes: every ancestor directory, the configfile's own directory
    with its contents, then everything else under the app dir, which keeps
    the mirror's control files out of the push and out of `--delete`'s reach.
    """
    if configfile is None:
        return []
    parent = PurePosixPath(configfile).parent
    if parent.parts[:1] != (control.APP_DIR,):
        return []
    ancestors = [PurePosixPath(*parent.parts[:n]) for n in range(1, len(parent.parts))]
    return [
        *[f"--include=/{ancestor}/" for ancestor in ancestors],
        f"--include=/{parent}/***",
        f"--exclude=/{control.APP_DIR}/**",
    ]


def _write_exclude_file(patterns: list[str]) -> Path:
    """`patterns` in a temp file for `--exclude-from`, the caller unlinks it.

    Newline-delimited rather than `--from0`, which macOS openrsync lacks.
    """
    with tempfile.NamedTemporaryFile("w", suffix=".exclude", delete=False) as handle:
        handle.write("".join(f"{pattern}\n" for pattern in patterns))
    return Path(handle.name)


def _protect(pattern: str) -> str:
    """`pattern` as an rsync protect rule, a `dir/` covering its contents too."""
    return f"{pattern.rstrip('/')}/***" if pattern.endswith("/") else pattern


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

# Seconds between heartbeat touches, passed to the shared wrapper.
HEARTBEAT_INTERVAL = 5
# A heartbeat older than this, by the remote clock, means the controller
# (and whatever it spawned) has died without leaving an exit code behind.
HEARTBEAT_STALE = 60.0

_CONTROL_TIMEOUT = 60.0
_PUSH_TIMEOUT = 3600.0
_PULL_TIMEOUT = 3600.0
_HEARTBEAT_POLL_INTERVAL = 0.5
_HEARTBEAT_POLL_TIMEOUT = 30.0
_CANCEL_POLL_INTERVAL = 0.5
_CANCEL_POLL_TIMEOUT = 5.0
_PROFILE_MISSING_EXIT = 3
# Where Snakemake looks after the user's config dir; tests point it elsewhere.
SYSTEM_PROFILE_ROOT = "/etc/xdg/snakemake"
# Snakemake >= 8 reads the v8+ file in preference to `config.yaml`.
_PROFILE_FILES = ("config.v8+.yaml", "config.yaml")
_MAX_TAIL_LIMIT = 1 << 20  # 1 MiB

# rsync's own `-vv` report of a path `--update` left alone because the
# workdir's copy is newer than the mirror's, one per line.
_SKIPPED_PATH_RE = re.compile(r"^(?P<path>.+) is newer$", re.MULTILINE)


def _ssh_control_root() -> Path:
    """This process's own per-uid parent for every backend's ControlMaster
    socket directory.

    Named by uid, not a fixed name: a predictable, world-writable parent
    (e.g. plain `/tmp/pypsa-app-ssh` on a Linux host with `TMPDIR` unset)
    would let another local user pre-create it, plant a symlink, or leave
    behind a directory ssh's own `ControlPath` checks never notice, then
    race this process's mux socket. Refuses outright rather than adopting
    either. The check runs after `mkdir`, via `lstat` (which does not follow
    a symlink), rather than before it: a check-then-mkdir order leaves a
    window for a symlink planted between the two, which `mkdir(exist_ok=True)`
    and a follow-on `stat()` would both silently follow. A dangling symlink
    fails `mkdir(exist_ok=True)` itself (its `is_dir()` re-check follows the
    link to nothing), so that's caught here too rather than escaping as a
    raw `FileExistsError`; a symlink to an existing directory instead reaches
    the `lstat` check below.
    """
    root = Path(tempfile.gettempdir()) / f"pypsa-app-ssh-{os.getuid()}"
    try:
        root.mkdir(mode=0o700, exist_ok=True)
    except FileExistsError as exc:
        msg = f"refusing ssh control root {root}: {exc}"
        raise ComputeError(500, msg) from exc
    st = os.lstat(root)
    if not stat.S_ISDIR(st.st_mode):
        msg = f"refusing ssh control root {root}: not a directory"
        raise ComputeError(500, msg)
    if st.st_uid != os.getuid():
        msg = f"refusing ssh control root {root}: owned by uid {st.st_uid}"
        raise ComputeError(500, msg)
    return root


class SlurmSshComputeBackend:
    """`ComputeBackend` for one `SlurmSshBackendSpec`, driven over one `SshSession`."""

    def __init__(self, spec: SlurmSshBackendSpec, session: SshSession) -> None:
        self._spec = spec
        self._session = session
        # The login node's $HOME, fetched once for every ~-rooted spec path.
        self._home: str | None = None

    @classmethod
    def from_spec(cls, spec: SlurmSshBackendSpec) -> SlurmSshComputeBackend:
        """Build over a fresh `SshSession`, its ControlMaster socket
        directly under `_ssh_control_root()`.

        Deliberately not under the app's data dir: a mux socket is
        per-process runtime state, not durable data. A bind or network mount
        (a gRPC-FUSE/VirtioFS Docker Desktop mount, NFS, ...) can refuse the
        link() a unix socket needs there, and `/data` is shared between the
        api and prefect-worker containers, either of which may build this
        backend, so a path under it would let two processes in different
        containers collide on the same socket path for one master neither
        of them can reach. Not one subdirectory per backend name either: the
        name lives in `SshSession`'s own socket filename digest instead, so
        the path length stays independent of how long a backend's name is.
        """
        return cls(spec, SshSession(spec, _ssh_control_root()))

    def _resolve_remote(self, path: str) -> str:
        """`path` with a leading `~` replaced by the login node's `$HOME`.

        Exit 255 is a 503, anything else that yields no home is a 500.
        """
        if not path.startswith("~"):
            return path
        if self._home is None:
            result = self._session.run(
                'printf %s "$HOME"', check=False, timeout=_CONTROL_TIMEOUT
            )
            if result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
                raise ComputeError(503, result.stderr.strip())
            home = result.stdout.strip() if result.ok else ""
            if not home:
                msg = f"could not resolve the home directory on {self._spec.host}"
                raise ComputeError(500, msg)
            self._home = home
        return f"{self._home}{path[1:]}"

    @property
    def study_config(self) -> dict[str, Any]:
        """The spec's `config`, the cluster's facts a study's config starts from."""
        return self._spec.config

    @property
    def remote_root(self) -> str:
        """The spec's `remote_root`, its `~` resolved on the login node."""
        return self._resolve_remote(self._spec.remote_root)

    @property
    def pixi_cache_dir(self) -> str | None:
        """The spec's `pixi_cache_dir` resolved the same way, `None` when unset."""
        if self._spec.pixi_cache_dir is None:
            return None
        return self._resolve_remote(self._spec.pixi_cache_dir)

    def mirror(self, workdir: str) -> str:
        """The mirrored copy of `workdir` on the cluster's login node."""
        digest = hashlib.sha256(workdir.encode()).hexdigest()[:8]
        return f"{self.remote_root}/{PurePosixPath(workdir).name}-{digest}"

    @property
    def pixi_path(self) -> str:
        """Where the bootstrapped pixi lives on the cluster."""
        return pixi_binary_path(self.remote_root)

    def _retrieved_inputs(self, workdir: str) -> tuple[str, ...]:
        """Root-anchored rsync patterns for the workflow's retrieved inputs.

        The workflow is the profile `origin` resolves to. A workdir with no
        `origin`, or one without a profile, has none.
        """
        result = run_git(
            ["remote", "get-url", "origin"], cwd=Path(workdir), check=False
        )
        profile = profile_for_url(result.stdout.strip()) if result.ok else None
        if profile is None:
            return ()
        return tuple(f"/{root}" for root in profile.retrieved_inputs)

    def _ignored_input_excludes(
        self, workdir: str, roots: tuple[str, ...], job_id: str
    ) -> list[str]:
        """Root-anchored excludes for the hub's gitignored content under `roots`.

        What the workflow retrieved there on the hub (a stale or truncated
        download) must never overwrite the cluster's own copy, while tracked
        and untracked-not-ignored inputs still push. A path holding a newline
        can't be written to an exclude file, so it is left out and pushes.
        """
        if not roots:
            return []
        result = run_git(
            [
                "ls-files",
                "-z",
                "--others",
                "--ignored",
                "--exclude-standard",
                "--directory",
                "--",
                *[root.lstrip("/") for root in roots],
            ],
            cwd=Path(workdir),
            check=False,
        )
        if not result.ok:
            # Pushing without these would overwrite the cluster's downloads.
            msg = "could not list the workdir's ignored inputs"
            raise ComputeError(500, msg)
        excludes = []
        for path in result.stdout.split("\0"):
            if not path:
                continue
            if "\n" in path:
                logger.warning(
                    "Pushing an ignored input whose name holds a newline",
                    extra={"job_id": job_id},
                )
                continue
            excludes.append(f"/{escape_pattern(path)}")
        return excludes

    def resolve_profile(self) -> ProfileResources:
        """Find the Snakemake profile on the login node and read its resources.

        A missing or unparsable profile is a 422.
        """
        name = shlex.quote(self._spec.profile)
        files = " ".join(shlex.quote(f) for f in _PROFILE_FILES)
        command = (
            'for d in "${XDG_CONFIG_HOME:-$HOME/.config}"/snakemake/'
            f"{name} {shlex.quote(SYSTEM_PROFILE_ROOT)}/{name}; do "
            f'for f in {files}; do if [ -f "$d/$f" ]; then '
            'cat "$d/$f"; exit 0; fi; done; '
            "done; exit 3"
        )
        result = self._session.run(command, check=False, timeout=_CONTROL_TIMEOUT)
        if result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            raise ComputeError(503, result.stderr.strip())
        if result.returncode == _PROFILE_MISSING_EXIT:
            raise ComputeError(
                422,
                REASON_PROFILE_MISSING.format(
                    name=self._spec.profile, host=self._spec.host
                ),
            )
        if not result.ok:
            msg = result.stderr.strip() or "slurm profile probe failed"
            raise ComputeError(500, msg)
        try:
            return parse_profile_resources(result.stdout)
        except ProfileParseError as exc:
            msg = REASON_PROFILE_INVALID.format(
                name=self._spec.profile, host=self._spec.host
            )
            raise ComputeError(422, msg) from exc

    def _cleanup_failed_launch(self, rctl: PurePosixPath, hctl: Path) -> None:
        """Best-effort teardown of a `create` that never reached a live heartbeat.

        Leaves nothing behind so a retried `create` starts clean, the same as
        runner's own `create` cleaning up a spawn that never started.
        The remote removal is itself best-effort, a timeout or transport
        failure here must not replace whatever error triggered this cleanup
        (`create`'s own `except ComputeError: ... raise` re-raises the
        original after calling this).
        """
        try:
            self._session.run(f"rm -rf {shlex.quote(str(rctl))}", check=False)
        except ComputeError:
            logger.warning(
                "Failed to remove remote control dir %s during cleanup",
                rctl,
                exc_info=True,
            )
        shutil.rmtree(hctl, ignore_errors=True)

    def _check_no_live_siblings(self, workdir: str, job_id: str) -> None:
        """Refuse a new run while another job's mirror is still `running`.

        One workdir mirrors to one directory on the login node. Two runs
        mutating it at once would corrupt each other's output. Only a
        missing sibling control directory (`JobNotFoundError`, a launch that
        never got as far as writing `run.sh`) is skipped. Any other
        `ComputeError` (a transport failure probing a sibling) propagates so
        `create` refuses outright rather than risking `rsync --delete` over
        a mirror a sibling run might still be writing to.
        """
        mirror = self.mirror(workdir)
        runs_root = str(PurePosixPath(mirror) / control.APP_DIR / control.RUNS_DIR)
        listing = self._session.run(
            f"find {shlex.quote(runs_root)} -mindepth 1 -maxdepth 1 -type d "
            "-printf '%f\\n' 2>/dev/null",
            check=False,
            timeout=_CONTROL_TIMEOUT,
        )
        if listing.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            raise ComputeError(503, listing.stderr.strip())
        for raw_name in listing.stdout.splitlines():
            name = raw_name.strip()
            if not name or name == job_id:
                continue
            try:
                sibling = self.status(name, workdir)
            except JobNotFoundError:
                continue
            if sibling.state == "running":
                msg = "Another run is still active in this project"
                raise ComputeError(409, msg)

    def _push_workdir(
        self,
        workdir: str,
        mirror: str,
        job_id: str,
        configfile: str | None,
        keep: list[str],
    ) -> None:
        """Mirror the hub workdir onto the cluster, `--delete` included."""
        retrieved = self._retrieved_inputs(workdir)
        push_args = [
            "-a",
            "--delete",
            *_configfile_includes(configfile),
            *[f"--exclude={pattern}" for pattern in PUSH_EXCLUDES],
            # Protect, not exclude: hub files still push, but `--delete`
            # keeps what the cluster made under paths that never pull back.
            *[f"--filter=P {_protect(p)}" for p in keep],
            *[f"--filter=P {_protect(p)}" for p in retrieved],
        ]
        ignored = self._ignored_input_excludes(workdir, retrieved, job_id)
        exclude_from = _write_exclude_file(ignored) if ignored else None
        try:
            if exclude_from is not None:
                push_args.append(f"--exclude-from={exclude_from}")
            push_args += [f"{workdir}/", f"{self._session.target}:{mirror}/"]
            self._session.rsync(push_args, timeout=_PUSH_TIMEOUT)
        finally:
            if exclude_from is not None:
                exclude_from.unlink(missing_ok=True)

    def create(
        self, job_id: str, spec: JobCreate, keep: list[str]
    ) -> JobStatusResponse:
        """Resolve the profile, mirror the workdir, push control files and launch.

        Idempotent on `job_id`. A mirror whose control directory already has
        `run.sh` is never re-pushed or re-launched, its current `status` is
        returned instead.
        """
        require_valid_job_id(job_id)
        workdir = spec.workdir_path
        require_valid_workdir(workdir)
        try:
            snakemake_args = render(
                merge(
                    parse(
                        [
                            "--profile",
                            self._spec.profile,
                            *self._spec.snakemake_args,
                        ]
                    ),
                    parse(spec.snakemake_args),
                )
            )
        except SnakemakeArgsError as exc:
            raise ComputeError(422, str(exc)) from exc

        mirror = self.mirror(workdir)
        rctl = control.control_dir(mirror, job_id)
        hctl_path = Path(control.control_dir(workdir, job_id))

        marker = str(rctl / control.RUN_SCRIPT)
        if self._session.file_size(marker) is not None:
            return self.status(job_id, workdir)

        self._check_no_live_siblings(workdir, job_id)
        resources = self.resolve_profile()

        sha_result = run_git(["rev-parse", "HEAD"], cwd=Path(workdir), check=False)
        status_result = run_git(
            ["status", "--porcelain"], cwd=Path(workdir), check=False
        )
        if not sha_result.ok or not status_result.ok:
            msg = f"workdir is not a git checkout: {workdir}"
            raise ComputeError(500, msg)
        git_sha = sha_result.stdout.strip()
        git_dirty = any(line.strip() for line in status_result.stdout.splitlines())

        try:
            # The push excludes `.pypsa-app/`, and GNU rsync creates only the
            # destination's last path segment, so the control dir is made here.
            self._session.run(
                f"mkdir -p {shlex.quote(mirror)} {shlex.quote(str(rctl))}",
                timeout=_CONTROL_TIMEOUT,
            )
            self._push_workdir(workdir, mirror, job_id, spec.configfile, keep)

            hctl_path.mkdir(parents=True, exist_ok=True)
            (hctl_path / control.GIT_FILE).write_text(
                json.dumps({"sha": git_sha, "dirty": git_dirty})
            )
            plugin_path = hctl_path / control.PLUGIN_DIR / DEPLOYED_PLUGIN_PATH
            plugin_path.parent.mkdir(parents=True, exist_ok=True)
            plugin_path.write_text(plugin_source())

            script = build_wrapper_script(
                pixi_path=self.pixi_path,
                control_dir=str(rctl),
                configfile=spec.configfile,
                snakemake_args=snakemake_args,
                job_id=job_id,
                cache_dir=f"{self.remote_root}/.cache",
                heartbeat_interval=HEARTBEAT_INTERVAL,
                setup_script=build_env_setup(
                    pixi_path=self.pixi_path,
                    pixi_version=PIXI_VERSION,
                    release_base=PIXI_RELEASE_BASE,
                    marker_path=env_marker_path(mirror),
                    srun_args=env_install_srun_args(resources),
                    pixi_cache_dir=self.pixi_cache_dir,
                ),
            )
            run_sh_path = hctl_path / control.RUN_SCRIPT
            run_sh_path.write_text(script)
            run_sh_path.chmod(0o755)

            self._session.rsync(
                ["-a", f"{hctl_path}/", f"{self._session.target}:{rctl}/"],
                timeout=_CONTROL_TIMEOUT,
            )

            self._session.run(
                f"cd {shlex.quote(mirror)} && setsid -f bash {shlex.quote(marker)} "
                "</dev/null >/dev/null 2>&1",
                timeout=_CONTROL_TIMEOUT,
            )
        except ComputeError:
            self._cleanup_failed_launch(rctl, hctl_path)
            raise

        heartbeat_path = str(rctl / control.HEARTBEAT_FILE)
        elapsed = 0.0
        while (
            self._session.file_size(heartbeat_path) is None
            and elapsed < _HEARTBEAT_POLL_TIMEOUT
        ):
            time.sleep(_HEARTBEAT_POLL_INTERVAL)
            elapsed += _HEARTBEAT_POLL_INTERVAL
        if self._session.file_size(heartbeat_path) is None:
            self._cleanup_failed_launch(rctl, hctl_path)
            msg = f"controller never started on {self._spec.host}"
            raise ComputeError(500, msg)

        return self.status(job_id, workdir)

    def _derive_state(self, stdout: str) -> tuple[JobState, int | None, str | None]:
        """Parse `status`'s combined probe output into a state and exit code.

        The probe's four `::`-delimited segments are the exit code (empty
        until the wrapper writes one), whether the cancelled marker exists,
        the heartbeat's mtime plus the login node's own current time (empty
        mtime when the heartbeat file has never been touched), and the
        `reason` control file's text (empty when absent).
        """
        parts = stdout.split("::\n", 3)
        if len(parts) != 4:  # noqa: PLR2004 the probe always prints exactly three separators
            msg = "unexpected slurm status probe output"
            raise ComputeError(500, msg)
        exit_text = parts[0].strip()
        cancelled = parts[1].strip() == "cancelled"
        tail_lines = [line for line in parts[2].splitlines() if line.strip()]
        reason = parts[3].strip() or None

        if len(tail_lines) == 2:  # noqa: PLR2004 heartbeat mtime + now
            heartbeat_mtime, now = int(tail_lines[0]), int(tail_lines[1])
        elif len(tail_lines) == 1:
            heartbeat_mtime, now = None, int(tail_lines[0])
        else:
            msg = "unexpected slurm status probe output"
            raise ComputeError(500, msg)

        if exit_text:
            return "exited", int(exit_text), reason
        if cancelled:
            return "exited", None, reason
        if heartbeat_mtime is not None:
            if now - heartbeat_mtime < HEARTBEAT_STALE:
                return "running", None, reason
            return "exited", None, reason
        return "queued", None, reason

    def _read_git_pin(self, hctl: Path) -> tuple[str | None, bool | None]:
        """The hub's own `hctl/git.json`, written once by `create`."""
        git_file = hctl / control.GIT_FILE
        if not git_file.exists():
            return None, None
        data = json.loads(git_file.read_text())
        return data.get("sha"), data.get("dirty")

    def status(self, job_id: str, workdir: str) -> JobStatusResponse:
        """This run's current state, one `ssh` round trip to the login node."""
        require_valid_job_id(job_id)
        require_valid_workdir(workdir)
        mirror = self.mirror(workdir)
        rctl = control.control_dir(mirror, job_id)
        hctl = Path(control.control_dir(workdir, job_id))

        command = (
            f"test -f {shlex.quote(str(rctl / control.RUN_SCRIPT))} || exit 3; "
            f"cat {shlex.quote(str(rctl / control.EXIT_FILE))} 2>/dev/null; echo; "
            "echo ::; "
            f"test -f {shlex.quote(str(rctl / control.CANCELLED_FILE))} && "
            "echo cancelled; echo ::; "
            f"stat -c %Y {shlex.quote(str(rctl / control.HEARTBEAT_FILE))} "
            "2>/dev/null; echo; date +%s; echo ::; "
            f"cat {shlex.quote(str(rctl / control.REASON_FILE))} 2>/dev/null; echo"
        )
        result = self._session.run(command, check=False, timeout=_CONTROL_TIMEOUT)
        if result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            raise ComputeError(503, result.stderr.strip())
        if result.returncode == 3:  # noqa: PLR2004 the probe's own not-found sentinel
            raise JobNotFoundError(404, f"no such job: {job_id}")
        if not result.ok:
            msg = result.stderr.strip() or "slurm status probe failed"
            raise ComputeError(500, msg)

        state, exit_code, reason = self._derive_state(result.stdout)
        git_sha, git_dirty = self._read_git_pin(hctl)
        return JobStatusResponse(
            job_id=job_id,
            state=state,
            exit_code=exit_code,
            reason=reason,
            git_sha=git_sha,
            git_dirty=git_dirty,
        )

    def tail(
        self,
        job_id: str,
        workdir: str,
        stream: Stream,
        offset: int,
        limit: int = 65536,
    ) -> TailResponse:
        """One chunk of `stream`, cut at the last newline unless the job has exited."""
        require_valid_job_id(job_id)
        require_valid_workdir(workdir)
        current = self.status(job_id, workdir)
        exited = current.state == "exited"

        mirror = self.mirror(workdir)
        rctl = control.control_dir(mirror, job_id)
        path = str(rctl / control.STREAM_FILES[stream])
        capped_limit = max(0, min(limit, _MAX_TAIL_LIMIT))
        raw = self._session.read_range(path, offset, capped_limit)

        if exited:
            kept = raw
        else:
            newline_at = raw.rfind(b"\n")
            kept = b"" if newline_at == -1 else raw[: newline_at + 1]

        return TailResponse(
            stream=stream,
            offset=offset,
            next_offset=offset + len(kept),
            data=kept.decode("utf-8", errors="replace"),
            exited=exited,
        )

    def workdir_relative(self, workdir: str, path: str) -> str | None:
        """`path` relative to the mirror, also from a symlink-resolved prefix.

        An absolute path outside the mirror still maps when it contains the
        mirror's own `<name>-<digest>` directory segment.
        """
        require_valid_workdir(workdir)
        mirror = self.mirror(workdir)
        resolved = contained_path(mirror, path)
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

    def read_workdir_tail(self, workdir: str, path: str, limit: int) -> str | None:
        """The last `limit` bytes of a regular file under the workdir's mirror."""
        require_valid_workdir(workdir)
        resolved = contained_path(self.mirror(workdir), path)
        if resolved is None:
            return None
        size = self._session.file_size(resolved)
        if size is None:
            return None
        raw = self._session.read_range(resolved, max(0, size - limit), limit)
        return raw.decode("utf-8", errors="replace")

    def find_job_logs(self, workdir: str, external_jobid: str) -> list[str]:
        """The scheduler's log files for the job under the mirror's
        `JOB_LOG_DIRS`, mirror-relative. One `find` over ssh; a missing
        directory is not an error, a transport failure is `ComputeError(503)`.
        """
        require_valid_workdir(workdir)
        if not valid_external_jobid(external_jobid):
            return []
        mirror = posixpath.normpath(self.mirror(workdir))
        roots = " ".join(
            shlex.quote(posixpath.join(mirror, rel)) for rel in JOB_LOG_DIRS
        )
        name = shlex.quote(f"*{external_jobid}*")
        result = self._session.run(
            f"find {roots} -type f -name {name} 2>/dev/null", check=False
        )
        if result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            raise ComputeError(503, result.stderr.strip())
        return sorted(
            posixpath.relpath(line.strip(), mirror)
            for line in result.stdout.splitlines()
            if line.strip()
            and job_log_matches(posixpath.basename(line.strip()), external_jobid)
        )

    def cancel(self, job_id: str, workdir: str) -> JobStatusResponse:
        """Terminate the run's scheduler jobs and process group, escalating
        to a forced kill if needed. A no-op, returning the current status,
        when the job already exited.
        """
        require_valid_job_id(job_id)
        require_valid_workdir(workdir)
        current = self.status(job_id, workdir)
        if current.state == "exited":
            return current

        mirror = self.mirror(workdir)
        rctl = control.control_dir(mirror, job_id)
        pid_path = str(rctl / control.PID_FILE)
        cancelled_path = str(rctl / control.CANCELLED_FILE)

        user = '"$USER"' if self._spec.user is None else shlex.quote(self._spec.user)
        term_result = self._session.run(
            f"squeue --user={user} --noheader "
            "--format='%i %Z' | "
            # Slurm records the resolved WorkDir, so a symlinked remote_root
            # (zecm's /scratch -> /beegfs/scratch) only matches once resolved.
            f"awk -v d=\"$(readlink -f {shlex.quote(mirror)})\" '$2==d {{print $1}}' | "
            "xargs -r scancel; "
            f"kill -TERM -- -$(cat {shlex.quote(pid_path)}) 2>/dev/null || true",
            check=False,
            timeout=_CONTROL_TIMEOUT,
        )
        if term_result.returncode == SSH_TRANSPORT_FAILURE_EXIT:
            raise ComputeError(503, term_result.stderr.strip())

        elapsed = 0.0
        alive = True
        while elapsed < _CANCEL_POLL_TIMEOUT:
            time.sleep(_CANCEL_POLL_INTERVAL)
            elapsed += _CANCEL_POLL_INTERVAL
            probe = self._session.run(
                f"kill -0 -- -$(cat {shlex.quote(pid_path)}) 2>/dev/null",
                check=False,
                timeout=_CONTROL_TIMEOUT,
            )
            if probe.returncode == SSH_TRANSPORT_FAILURE_EXIT:
                raise ComputeError(503, probe.stderr.strip())
            alive = probe.ok
            if not alive:
                break
        if alive:
            self._session.run(
                f"kill -KILL -- -$(cat {shlex.quote(pid_path)}) 2>/dev/null || true",
                check=False,
                timeout=_CONTROL_TIMEOUT,
            )

        self._session.run(
            f"touch {shlex.quote(cancelled_path)}", timeout=_CONTROL_TIMEOUT
        )
        return self.status(job_id, workdir)

    def delete(self, job_id: str, workdir: str) -> None:
        """Cancel if still live, then remove the remote and hub control directories."""
        require_valid_job_id(job_id)
        require_valid_workdir(workdir)
        current = self.status(job_id, workdir)
        if current.state != "exited":
            self.cancel(job_id, workdir)

        mirror = self.mirror(workdir)
        rctl = control.control_dir(mirror, job_id)
        hctl = Path(control.control_dir(workdir, job_id))

        self._session.run(f"rm -rf {shlex.quote(str(rctl))}", timeout=_CONTROL_TIMEOUT)
        shutil.rmtree(hctl, ignore_errors=True)

    def health(self) -> HealthResponse:
        """Transport reachability plus a lightweight `sinfo` probe.

        Never raises. An unreachable login node, or one whose `sinfo` times
        out or otherwise fails at the transport level, is reported as
        `degraded` rather than escaping as a `ComputeError` -- the run flow's
        own `_backend_runtime` calls this after a run finishes, and a
        stalled `slurmctld` must not fail that reporting.
        """
        transport = self._probe_step("true", timeout=PROBE_TIMEOUT)
        if transport is not None:
            return HealthResponse(
                status="degraded", transport=False, runtime="slurm", detail=transport
            )
        slurm = self._probe_step("sinfo", timeout=15.0)
        if slurm is not None:
            return HealthResponse(
                status="degraded", transport=True, runtime="slurm", detail=slurm
            )
        return HealthResponse(status="ok", transport=True, runtime="slurm")

    def _probe_step(self, command: str, *, timeout: float) -> str | None:
        """`None` when `command` exits 0 on the login node, else its own error text."""
        try:
            result = self._session.run(command, timeout=timeout, check=False)
        except ComputeError as exc:
            logger.warning(
                "%s probe failed for slurm backend %s",
                command,
                self._spec.name,
                exc_info=True,
            )
            return exc.detail
        if result.ok:
            return None
        return result.stderr.strip() or f"{command} failed"

    def collect(
        self,
        job_id: str,
        workdir: str,
        pull: list[str] | None,
    ) -> CollectResult:
        """Pull the mirror's outputs back into the hub workdir.

        A no-op, returning an empty result, when this run never reached the
        mirror: a `create` that failed before pushing, or the 409 refusal
        `_check_no_live_siblings` raises, leaves no `rctl/run.sh` marker, and
        without one there is either nothing to pull (rsync would just fail)
        or -- since `mirror` is keyed on the workdir, not the job -- a live
        sibling's half-written mirror to pull by mistake.

        `--update` (hub-wins) skips any workdir path whose own mtime is
        newer than the mirror's. Those are read back off rsync's own `-vv`
        "<path> is newer" lines into `skipped_paths`, workdir-relative as
        rsync prints them. No `--delete`, a pull never prunes the hub.
        `pull`, when given, restricts the transfer to those patterns (still
        under the fixed excludes and the workflow's retrieved inputs). `None`
        pulls everything else. A transport failure raises `ComputeError`
        and leaves the hub as it was.
        """
        require_valid_job_id(job_id)
        require_valid_workdir(workdir)
        mirror = self.mirror(workdir)
        rctl = control.control_dir(mirror, job_id)
        marker = str(rctl / control.RUN_SCRIPT)
        if self._session.file_size(marker) is None:
            return CollectResult()

        retrieved = self._retrieved_inputs(workdir)
        args = [
            "-a",
            "--update",
            "--itemize-changes",
            "-vv",
            "--copy-links",
            *[f"--exclude={pattern}" for pattern in PULL_EXCLUDES],
            *[f"--exclude={pattern}" for pattern in retrieved],
        ]
        if pull is not None:
            args += [
                "--prune-empty-dirs",
                "--include=*/",
                *[f"--include={pattern}" for pattern in pull],
                "--exclude=*",
            ]
        args += [f"{self._session.target}:{mirror}/", f"{workdir}/"]

        result = self._session.rsync(args, timeout=_PULL_TIMEOUT)
        skipped_paths = _SKIPPED_PATH_RE.findall(result.stdout)

        self._restore_symlink_mtimes(mirror, workdir, set(skipped_paths), retrieved)

        return CollectResult(skipped_paths=skipped_paths)

    def _restore_symlink_mtimes(
        self,
        mirror: str,
        workdir: str,
        skipped_paths: set[str],
        retrieved: tuple[str, ...],
    ) -> None:
        """Give every pulled cache symlink back its own mtime.

        `--copy-links` pulls a mirror symlink as a plain file carrying its
        referent's mtime (`-a` includes `-t`), not the symlink's own mtime --
        so a cache hit Snakemake would otherwise see as freshly produced. One
        remote `find` lists every mirror symlink outside the run/cache/pixi
        trees and the `retrieved` roots (never pulled anyway) with its own
        mtime. Every listed path
        that landed on the hub as a regular file, and was not left alone by
        `--update`, gets that mtime back.
        """
        prunes = "".join(
            f"-not -path {shlex.quote(f'{mirror}{root}*')} " for root in retrieved
        )
        command = (
            f"find {shlex.quote(mirror)} -type l "
            "-not -path '*/.snakemake/*' -not -path '*/.pypsa-app/*' "
            f"-not -path '*/.pixi/*' {prunes}-printf '%P\\t%T@\\n'"
        )
        result = self._session.run(command, timeout=_PULL_TIMEOUT)
        for line in result.stdout.splitlines():
            rel_path, sep, raw_mtime = line.partition("\t")
            if not sep or not rel_path:
                continue
            # ponytail: a cache hit whose referent is older than the hub's
            # existing copy shows up here as skipped (rsync's --update
            # compares the dereferenced source's mtime) even though the
            # content is identical, harmless since it's listed anyway.
            if rel_path in skipped_paths:
                continue
            target = Path(workdir) / rel_path
            if target.is_file() and not target.is_symlink():
                mtime = float(raw_mtime)
                os.utime(target, (mtime, mtime))
