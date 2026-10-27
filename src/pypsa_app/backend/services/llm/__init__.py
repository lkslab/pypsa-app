"""The model connections and the curated catalogue, off the turn hot path.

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
    decision_model,
    decision_settings,
    decision_under_test,
    llm_settings,
    resolve_connection,
    resolve_decision,
    save_and_test,
    save_connection,
    save_llm_settings,
    test_llm_connection,
    test_llm_decision,
    update_agent_model,
)
from pypsa_app.backend.services.llm.probe import (
    Connection,
    DecisionConnection,
    FetchedModel,
    ProbeResult,
    list_endpoint_models,
    probe_model,
    test_connection,
    test_decision,
)

__all__ = [
    "AgentCapability",
    "Connection",
    "DecisionConnection",
    "FetchedModel",
    "ProbeResult",
    "agent_capability",
    "agent_models",
    "allowed_models",
    "connection_settings",
    "connection_under_test",
    "decision_model",
    "decision_settings",
    "decision_under_test",
    "list_endpoint_models",
    "list_models",
    "llm_settings",
    "probe_model",
    "resolve_connection",
    "resolve_decision",
    "save_and_test",
    "save_connection",
    "save_llm_settings",
    "sync",
    "test_connection",
    "test_decision",
    "test_llm_connection",
    "test_llm_decision",
    "update_agent_model",
    "update_model",
    "validated_model",
]
