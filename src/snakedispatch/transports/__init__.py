"""Transport implementations, process execution exposed eagerly, SSH lazily wired.

`ProcessTransport` has no optional dependency and is exposed eagerly.
`SSHTransport` needs `asyncssh` (the server extra), so it is reached through
`ssh_transport()`, which imports the `transports.ssh` module, and therefore
`asyncssh`, only when a caller actually wants an SSH transport.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from snakedispatch.transports.process import ProcessTransport

if TYPE_CHECKING:
    from snakedispatch.transport import SSHConfig
    from snakedispatch.transports.ssh import SSHTransport

__all__ = ["ProcessTransport", "ssh_transport"]


def ssh_transport(config: SSHConfig) -> SSHTransport:
    """Construct an `SSHTransport`, importing `asyncssh` on demand."""
    from snakedispatch.transports.ssh import (  # noqa: PLC0415 deferred, so asyncssh imports only once SSH is selected
        SSHTransport,
    )

    return SSHTransport(config)
