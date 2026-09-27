"""Transport implementations, process execution exposed eagerly, microVM
wired lazily behind its own optional dependency.

`ProcessTransport` has no optional dependency and is exposed eagerly.
`MicroVMTransport` needs `microsandbox` (the `sandbox` extra).
`runner.backend.build_backend` imports `runner.transports.microvm`
directly, and only when `local_runtime` is `"microvm"`, so importing this
package never touches the SDK.
"""

from __future__ import annotations

from runner.transports.process import ProcessTransport

__all__ = ["ProcessTransport"]
