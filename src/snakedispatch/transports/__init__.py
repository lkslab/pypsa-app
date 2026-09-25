"""Transport implementations, process execution exposed eagerly, microVM
wired lazily behind its own optional dependency.

`ProcessTransport` has no optional dependency and is exposed eagerly.
`MicroVMTransport` needs `microsandbox` (the `sandbox` extra).
`snakedispatch.backend.build_backend` imports `snakedispatch.transports.microvm`
directly, and only when `local_runtime` is `"microvm"`, so importing this
package never touches the SDK.
"""

from __future__ import annotations

from snakedispatch.transports.process import ProcessTransport

__all__ = ["ProcessTransport"]
