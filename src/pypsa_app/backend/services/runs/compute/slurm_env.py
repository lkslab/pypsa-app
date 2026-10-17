"""The `slurm-ssh` backend's environment setup: pixi bootstrap and a Slurm install job.

`build_env_setup` renders the bash fragment `build_wrapper_script` runs as its
`setup_script` on the login node: it bootstraps the pinned pixi and installs
the environment with `srun pixi install --locked`, skipped while the marker
file holds the lockfile hash. Console lines and failure reasons are module
constants the integration suite asserts on.
"""

from __future__ import annotations

import math
import re
import shlex
from dataclasses import dataclass
from pathlib import PurePosixPath

import yaml

from runner.control import APP_DIR, REASON_FILE

ENV_MARKER_FILE = "env-lock.sha256"
ENV_READY_TIMEOUT_SECONDS = 90
ENV_READY_INTERVAL_SECONDS = 5
# Left unquoted in the script so `$USER` expands on the compute node.
DEFAULT_PIXI_CACHE_DIR = "/tmp/pypsa-app-pixi-cache-$USER"  # noqa: S108

MSG_PIXI_READY = "[pypsa-app] pixi {version} ready at {path}"
MSG_PIXI_INSTALL = "[pypsa-app] installing pixi {version} to {path}"
MSG_ENV_READY = "[pypsa-app] environment matches the lockfile, skipping install"
MSG_ENV_INSTALL = (
    "[pypsa-app] installing the environment from the lockfile as a Slurm job"
)
MSG_ENV_READY_CHECK = (
    "[pypsa-app] checking the installed environment is usable from the login node"
)

REASON_PIXI_BOOTSTRAP_FAILED = (
    "pixi {version} could not be installed under the cluster account (see the run log)"
)
REASON_NO_LOCKFILE = (
    "the workflow has no pixi.lock; the slurm-ssh backend installs environments"
    " from the lockfile only"
)
REASON_ENV_INSTALL_FAILED = (
    "pixi install --locked exited with code {code} in the environment install job"
    " (see the run log)"
)
REASON_ENV_NOT_READY = (
    "the freshly installed environment was not usable from the login node within"
    " {seconds} seconds after the install job (see the run log)"
)

_RESOURCE_KEYS = {"slurm_partition": "partition", "slurm_account": "account"}
_BARE_WORD = re.compile(r"[A-Za-z0-9_.-]+")
_QUOTED = re.compile(r"""(['"])(.*)\1""", re.DOTALL)


class ProfileParseError(ValueError):
    """A Snakemake profile that is not a YAML mapping."""


@dataclass(frozen=True)
class ProfileResources:
    """The Slurm partition and account a profile's `default-resources` name."""

    partition: str | None
    account: str | None


def pixi_binary_path(remote_root: str) -> str:
    """Return where the bootstrapped pixi lives under the cluster `remote_root`."""
    return f"{remote_root}/.pixi/bin/pixi"


def env_marker_path(mirror: str) -> str:
    """Return the lock-hash marker's path inside the `mirror`'s app directory."""
    return f"{mirror}/{APP_DIR}/{ENV_MARKER_FILE}"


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
    """Read the partition and account from a Snakemake profile's YAML.

    Only bare words and quoted literals count, anything else yields None.
    Raises `ProfileParseError` when the text is not a YAML mapping.
    """
    try:
        doc = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        msg = "not valid YAML"
        raise ProfileParseError(msg) from exc
    if not isinstance(doc, dict):
        msg = "not a YAML mapping"
        raise ProfileParseError(msg)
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


def env_install_srun_args(resources: ProfileResources) -> list[str]:
    """Return the `srun` arguments of the environment install job."""
    args = ["--ntasks=1", "--cpus-per-task=2", "--time=60", "--job-name=pypsa-app-env"]
    if resources.partition:
        args.append(f"--partition={resources.partition}")
    if resources.account:
        args.append(f"--account={resources.account}")
    return args


def _fail(reason: str) -> str:
    """Return one bash line writing `reason` to the reason file and failing."""
    return f"printf '%s\\n' {shlex.quote(reason)} > \"$CTL/{REASON_FILE}\"; return 1"


def build_env_setup(  # noqa: PLR0913
    *,
    pixi_path: str,
    pixi_version: str,
    release_base: str,
    marker_path: str,
    srun_args: list[str],
    pixi_cache_dir: str | None = None,
    ready_timeout: int = ENV_READY_TIMEOUT_SECONDS,
    ready_interval: int = ENV_READY_INTERVAL_SECONDS,
) -> str:
    """Return the bash setup fragment for `build_wrapper_script(setup_script=...)`.

    Each failure writes its reason to `$CTL/reason` and `return`s non-zero,
    never `exit`. `pixi_cache_dir` moves the install job's package cache off
    node-local `/tmp` onto a shared path the cluster's filesystem can lock.
    After a fresh install the fragment retries `pixi run python -c pass` on the
    login node every `ready_interval` seconds for up to `ready_timeout`, so a
    shared filesystem has propagated the environment before the marker is written.
    """
    pixi = shlex.quote(pixi_path)
    version = shlex.quote(pixi_version)
    marker = shlex.quote(marker_path)
    marker_dir = shlex.quote(str(PurePosixPath(marker_path).parent))
    base = shlex.quote(release_base.rstrip("/"))
    bootstrap_failed = _fail(REASON_PIXI_BOOTSTRAP_FAILED.format(version=pixi_version))
    ready = shlex.quote(MSG_PIXI_READY.format(version=pixi_version, path=pixi_path))
    installing = shlex.quote(
        MSG_PIXI_INSTALL.format(version=pixi_version, path=pixi_path)
    )
    reason_format = shlex.quote(REASON_ENV_INSTALL_FAILED.replace("%", "%%"))
    reason_format = reason_format.replace("{code}", "%s")
    install_failed = (
        f'printf \'%s\\n\' "$(printf {reason_format} "$INSTALL_EXIT")"'
        f' > "$CTL/{REASON_FILE}"; return 1'
    )
    attempts = max(1, math.ceil(ready_timeout / max(ready_interval, 1)))
    not_ready = _fail(REASON_ENV_NOT_READY.format(seconds=ready_timeout))
    srun = " ".join(shlex.quote(a) for a in srun_args)
    if pixi_cache_dir is None:
        cache = f'"{DEFAULT_PIXI_CACHE_DIR}"'
        make_cache = ""
    else:
        cache = shlex.quote(pixi_cache_dir)
        make_cache = f"mkdir -p {cache}\n"
    return f"""\
PIXI={pixi}
WANT_VERSION={version}
if [ "$("$PIXI" --version 2>/dev/null)" != "pixi $WANT_VERSION" ]; then
    echo {installing}
    case "$(uname -m)" in
        x86_64) PIXI_ARCH=x86_64 ;;
        aarch64|arm64) PIXI_ARCH=aarch64 ;;
        *)
            echo "[pypsa-app] unsupported machine type: $(uname -m)"
            {bootstrap_failed}
            ;;
    esac
    PIXI_BIN_DIR=$(dirname "$PIXI")
    mkdir -p "$PIXI_BIN_DIR" || {{ {bootstrap_failed}; }}
    PIXI_TMP=$(mktemp -d "$PIXI_BIN_DIR/.pixi-download.XXXXXX") \\
        || {{ {bootstrap_failed}; }}
    if curl -fsSL -o "$PIXI_TMP/pixi.tar.gz" \\
            {base}/v"$WANT_VERSION"/pixi-"$PIXI_ARCH"-unknown-linux-musl.tar.gz \\
        && tar -xzf "$PIXI_TMP/pixi.tar.gz" -C "$PIXI_TMP" pixi \\
        && chmod 755 "$PIXI_TMP/pixi" \\
        && mv -f "$PIXI_TMP/pixi" "$PIXI"; then
        rm -rf "$PIXI_TMP"
    else
        rm -rf "$PIXI_TMP"
        {bootstrap_failed}
    fi
    if [ "$("$PIXI" --version 2>/dev/null)" != "pixi $WANT_VERSION" ]; then
        {bootstrap_failed}
    fi
fi
echo {ready}

if [ ! -f pixi.lock ]; then
    {_fail(REASON_NO_LOCKFILE)}
fi

SHA256=sha256sum
command -v sha256sum >/dev/null 2>&1 || SHA256="shasum -a 256"
WANT=$($SHA256 pixi.lock pixi.toml pyproject.toml 2>/dev/null | $SHA256 | cut -d' ' -f1)
if [ -d .pixi/envs ] && [ "$(cat {marker} 2>/dev/null)" = "$WANT" ]; then
    echo {shlex.quote(MSG_ENV_READY)}
    return 0
fi

echo {shlex.quote(MSG_ENV_INSTALL)}
# Package cache defaults to node-local /tmp, rattler's file locks hang on BeeGFS.
{make_cache}srun {srun} env PIXI_CACHE_DIR={cache} \\
    "$PIXI" install --locked
INSTALL_EXIT=$?
if [ "$INSTALL_EXIT" -ne 0 ]; then
    {install_failed}
fi
echo {shlex.quote(MSG_ENV_READY_CHECK)}
ENV_USABLE=0
for ATTEMPT in $(seq 1 {attempts}); do
    if "$PIXI" run python -c pass; then
        ENV_USABLE=1
        break
    fi
    if [ "$ATTEMPT" -lt {attempts} ]; then
        sleep {int(ready_interval)}
    fi
done
if [ "$ENV_USABLE" -ne 1 ]; then
    {not_ready}
fi
mkdir -p {marker_dir}
echo "$WANT" > {marker}
"""
