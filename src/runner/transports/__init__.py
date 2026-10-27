"""Transport implementations, process execution exposed eagerly.

Only `runner.exechost.app` imports `runner.transports.microvm`, so importing
this package never touches `microsandbox`.
"""

from __future__ import annotations

from runner.transports.process import ProcessTransport

__all__ = ["ProcessTransport"]
