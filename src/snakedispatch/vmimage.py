"""Sandbox image resolution shared by the agent's tool runtime and the
launcher's microVM transport, over the microsandbox SDK.

`microsandbox` is imported lazily, inside `prepare_image` itself, never at
module level: importing `snakedispatch.vmimage` must never require the
`sandbox` extra, since the launcher and settings modules that reference this
package are loaded in every install, local mode included.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from microsandbox import PullPolicy


class VmImageError(RuntimeError):
    """The configured sandbox image could not be resolved; the message names
    the setting and the SDK failure."""


@dataclass(frozen=True)
class PreparedImage:
    """A resolved sandbox image: the reference to boot, its pull policy, and
    the manifest digest reported after resolution."""

    ref: str
    pull_policy: PullPolicy
    digest: str | None


async def prepare_image(setting: str, *, loaded_tag: str) -> PreparedImage:
    """Resolve `setting` (a tarball path or a registry reference) to a
    `PreparedImage`.

    An existing file path is loaded into the SDK's image store under
    `loaded_tag` with `PullPolicy.NEVER`, so both start() and every later
    call reference the same tag regardless of the tarball's own image name.
    Anything else is treated as a registry reference with
    `PullPolicy.IF_MISSING`. Any `MicrosandboxError`, from either the load or
    the digest lookup, raises `VmImageError` naming `setting`.
    """
    from microsandbox import Image, MicrosandboxError, PullPolicy  # noqa: PLC0415

    if Path(setting).is_file():  # noqa: ASYNC240 single cheap local-FS stat
        ref = loaded_tag
        pull_policy = PullPolicy.NEVER
    else:
        ref = setting
        pull_policy = PullPolicy.IF_MISSING

    try:
        if pull_policy is PullPolicy.NEVER:
            await Image.load(setting, tag=loaded_tag)
        digest = (await Image.get(ref)).manifest_digest
    except MicrosandboxError as e:
        msg = f"sandbox image {setting} could not be loaded: {type(e).__name__}"
        raise VmImageError(msg) from e

    return PreparedImage(ref=ref, pull_policy=pull_policy, digest=digest)
