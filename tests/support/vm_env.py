"""Runner-environment gates for microvm tests."""

from __future__ import annotations

import os

# Blacksmith's CI runners reached the internet through a user-mode gvproxy
# gateway (192.168.127.1) that could not carry a nested microsandbox guest's
# public TLS egress: DNS and TCP open, the handshake resets. The guest's NAT
# runs in its own namespace, off the host firewall, so no host-side fix
# applies. Set on the Sandbox (KVM) job to relax only the positive "network
# still works" controls; the security assertions (private/link-local refused,
# tool job has no network) keep running. See lkslab/pypsa-app#250.
NO_NESTED_EGRESS = os.environ.get("PYPSA_APP_TEST_NO_NESTED_EGRESS") == "1"
