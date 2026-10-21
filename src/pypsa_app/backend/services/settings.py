"""The assistant connections and model catalogue settings, as the API reports them."""

from sqlalchemy.orm import Session

from pypsa_app.backend.schemas.settings import (
    AgentBootstrapRefusal,
    AgentConnectionTestRequest,
    AgentConnectionTestResult,
    AgentLLMSaveResponse,
    AgentLLMSettingsResponse,
    AgentLLMSettingsUpdate,
    AgentModelEntry,
    AgentModelsResponse,
    AgentModelUpdate,
)
from pypsa_app.backend.services.agent import llm


def _test_result(result: llm.ConnectionTest) -> AgentConnectionTestResult:
    return AgentConnectionTestResult(
        outcome=result.outcome,
        model_count=result.model_count,
        status_code=result.status_code,
        message=result.message,
    )


def _models_response(view: llm.ModelsView) -> AgentModelsResponse:
    return AgentModelsResponse(
        models=[
            AgentModelEntry(
                id=m.id,
                context_length=m.context_length,
                enabled=m.enabled,
                default=m.default,
                available=m.available,
                probe_status=m.probe_status,
                probe_message=m.probe_message,
                probe_checked_at=m.probe_checked_at,
            )
            for m in view.models
        ],
        bootstrap_refusal=(
            AgentBootstrapRefusal(
                message=view.bootstrap_refusal.message,
                checked_at=view.bootstrap_refusal.checked_at,
            )
            if view.bootstrap_refusal is not None
            else None
        ),
        error=view.error,
    )


def llm_settings(db: Session) -> AgentLLMSettingsResponse:
    """Both resolved connections, carrying whether a key is set but never the key."""
    base_url, has_api_key, configured = llm.connection_settings(db)
    decision_base_url, decision_has_api_key, mirrors_chat = (
        llm.decision_connection_settings(db)
    )
    return AgentLLMSettingsResponse(
        base_url=base_url,
        has_api_key=has_api_key,
        configured=configured,
        decision_model=llm.decision_model(db),
        decision_base_url=decision_base_url,
        decision_has_api_key=decision_has_api_key,
        decision_mirrors_chat=mirrors_chat,
    )


def save_llm_settings(
    db: Session, body: AgentLLMSettingsUpdate
) -> AgentLLMSaveResponse:
    """Apply the update, then report the resolved connection and the test outcome."""
    tested = llm.save_and_test(db, body.model_dump(exclude_unset=True))
    return AgentLLMSaveResponse(
        **llm_settings(db).model_dump(),
        test=_test_result(tested) if tested is not None else None,
    )


def test_llm_connection(
    db: Session, body: AgentConnectionTestRequest
) -> AgentConnectionTestResult:
    """Test a connection without saving it. Blank fields use the saved values."""
    return _test_result(llm.test_connection(db, body.base_url, body.api_key))


def test_decision_llm_connection(
    db: Session, body: AgentConnectionTestRequest
) -> AgentConnectionTestResult:
    """Ask the decision model one question without saving anything. Blank
    fields use the connection the decision role is in effect sending on."""
    return _test_result(llm.test_decision_connection(db, body.base_url, body.api_key))


def agent_models(db: Session, *, refresh: bool) -> AgentModelsResponse:
    """The endpoint's catalogue merged with the curated rows."""
    return _models_response(llm.list_models(db, refresh=refresh))


def update_agent_model(db: Session, body: AgentModelUpdate) -> AgentModelsResponse:
    """Enable, disable or star one model."""
    return _models_response(
        llm.update_model(db, body.id, enabled=body.enabled, default=body.default)
    )
