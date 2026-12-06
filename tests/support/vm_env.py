"""Runner-environment gates for microvm tests."""

from __future__ import annotations

import os

# Opt-out for runners whose gateway can't carry a nested microsandbox guest's
# public TLS egress (DNS and TCP open, the handshake resets). The guest's NAT
# runs in its own namespace, off the host firewall, so no host-side fix
# applies. Set it to relax only the positive "network still works" controls;
# the security assertions (private/link-local refused, tool job has no
# network) keep running.
NO_NESTED_EGRESS = os.environ.get("PYPSA_APP_TEST_NO_NESTED_EGRESS") == "1"
