from __future__ import annotations

from typing import TYPE_CHECKING

from snakedispatch.backends.local import LocalBackend
from snakedispatch.config import LocalConfig, SlurmSSHConfig

if TYPE_CHECKING:
    from snakedispatch.backends.base import ComputeBackend


def create_backend(config: SlurmSSHConfig | LocalConfig) -> ComputeBackend:
    """Create the appropriate backend from config."""
    if isinstance(config, LocalConfig):
        return LocalBackend(config)
    from snakedispatch.backends.slurm_ssh import (  # noqa: PLC0415  # requires [slurm]
        SlurmSSHBackend,
    )

    return SlurmSSHBackend(config)
