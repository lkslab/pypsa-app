"""The model connection and the curated catalogue, off the turn hot path.

Layers, top-down: `connection` over `catalogue` over `probe`.
"""

from pypsa_app.backend.services.llm.catalogue import (
    allowed_models,
    list_models,
    sync,
    update_model,
    validated_model,
)
from pypsa_app.backend.services.llm.connection import (
    AgentCapability,
    agent_capability,
    agent_models,
    connection_settings,
    connection_under_test,
    llm_settings,
    resolve_connection,
    save_and_test,
    save_connection,
    save_llm_settings,
    sync_on_boot,
    test_llm_connection,
    update_agent_model,
)
from pypsa_app.backend.services.llm.probe import (
    Connection,
    FetchedModel,
    ProbeResult,
    list_endpoint_models,
    probe_model,
    test_connection,
)

__all__ = [
    "AgentCapability",
    "Connection",
    "FetchedModel",
    "ProbeResult",
    "agent_capability",
    "agent_models",
    "allowed_models",
    "connection_settings",
    "connection_under_test",
    "list_endpoint_models",
    "list_models",
    "llm_settings",
    "probe_model",
    "resolve_connection",
    "save_and_test",
    "save_connection",
    "save_llm_settings",
    "sync",
    "sync_on_boot",
    "test_connection",
    "test_llm_connection",
    "update_agent_model",
    "update_model",
    "validated_model",
]
