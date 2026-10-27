"""The httpx calls to the model endpoints. No database, no rows."""

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

import httpx

from pypsa_app.backend.models import utcnow
from pypsa_app.backend.schemas.settings import (
    AgentConnectionTestResult,
    AgentDecisionTestResult,
)
from pypsa_app.backend.schemas.turn import ModelKind

logger = logging.getLogger(__name__)

PROBE_MESSAGE_LIMIT = 300

# One fetched model id with its optional context length, in endpoint order.
FetchedModel = tuple[str, int | None]


@dataclass(frozen=True)
class Connection:
    base_url: str
    api_key: str | None


@dataclass(frozen=True)
class DecisionConnection:
    """`base_url` is the Decisions endpoint for kind "decision", else the chat URL."""

    base_url: str
    api_key: str | None
    model: str
    kind: ModelKind


@dataclass(frozen=True)
class ProbeResult:
    ok: bool
    message: str | None
    checked_at: datetime
    # The HTTP status, None when the endpoint was not reached.
    status: int | None


def refusal_text(raw: str) -> str:
    """The provider's own sentence from a JSON body, else the trimmed text."""
    try:
        data = json.loads(raw)
    except ValueError:
        return raw.strip()
    if isinstance(data, dict):
        err = data.get("error")
        found = err.get("message") if isinstance(err, dict) else data.get("message")
        if isinstance(found, str) and found.strip():
            return found.strip()
    return raw.strip()


def _redact(message: str | None, api_key: str | None) -> str | None:
    """Hide the key a provider may echo back in its refusal body."""
    if message is None or not api_key:
        return message
    return message.replace(api_key, "***")


def list_endpoint_models(
    connection: Connection,
) -> tuple[list[FetchedModel] | None, str | None, int | None]:
    """One `GET {base_url}/models`, returning (models, error label, HTTP status), the
    status None on a transport error."""
    url = connection.base_url.rstrip("/") + "/models"
    headers = (
        {"Authorization": f"Bearer {connection.api_key}"} if connection.api_key else {}
    )
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.get(url, headers=headers)
            resp.raise_for_status()
            data = resp.json().get("data", [])
        models: list[FetchedModel] = []
        for entry in data:
            if not isinstance(entry, dict) or not entry.get("id"):
                continue
            context_length = entry.get("context_length")
            models.append(
                (
                    entry["id"],
                    context_length if isinstance(context_length, int) else None,
                )
            )
    except Exception as exc:
        logger.warning("Could not list models from %s", url, exc_info=True)
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            text = refusal_text(exc.response.text)[:PROBE_MESSAGE_LIMIT]
            return None, text or f"HTTP {code}", code
        return None, type(exc).__name__, None
    return models, None, None


def probe_model(connection: Connection, model_id: str) -> ProbeResult:
    """One minimal chat completion against `model_id`, ok or refused."""
    url = connection.base_url.rstrip("/") + "/chat/completions"
    headers = (
        {"Authorization": f"Bearer {connection.api_key}"} if connection.api_key else {}
    )
    body = {
        "model": model_id,
        "messages": [{"role": "user", "content": "Hi"}],
        "max_tokens": 1,
    }
    ok = False
    status: int | None = None
    message: str | None
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(url, headers=headers, json=body)
        status = resp.status_code
        ok = resp.is_success
        message = None if ok else refusal_text(resp.text)[:PROBE_MESSAGE_LIMIT]
        if not ok and not message:
            message = f"HTTP {resp.status_code}"
    except Exception as exc:
        logger.warning("Could not probe model %s at %s", model_id, url, exc_info=True)
        message = f"Could not reach the endpoint: {type(exc).__name__}"
    return ProbeResult(ok=ok, message=message, checked_at=utcnow(), status=status)


def connection_test_result(
    fetched: list[FetchedModel] | None,
    label: str | None,
    status: int | None,
    api_key: str | None,
) -> AgentConnectionTestResult:
    """The test-button outcome for one `list_endpoint_models` result."""
    if fetched is not None:
        return AgentConnectionTestResult(
            outcome="ok", model_count=len(fetched), status_code=None, message=None
        )
    outcome: Literal["key_rejected", "unreachable"] = (
        "key_rejected" if status in (401, 403) else "unreachable"
    )
    return AgentConnectionTestResult(
        outcome=outcome,
        model_count=None,
        status_code=status,
        message=_redact(label, api_key),
    )


def test_connection(connection: Connection) -> AgentConnectionTestResult:
    """List the endpoint's models without writing anything. `ok` means reachable, not
    that the key was accepted."""
    fetched, label, status = list_endpoint_models(connection)
    return connection_test_result(fetched, label, status, connection.api_key)


def _is_decision_answer(raw: object) -> bool:
    """Whether a 2xx body carries a parseable noul answer for `check`."""
    answers = raw.get("answers") if isinstance(raw, dict) else None
    answer = answers.get("check") if isinstance(answers, dict) else None
    if not isinstance(answer, dict) or answer.get("type") != "noul":
        return False
    try:
        float(answer["noul"])
        float(answer["confidence"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return False
    return True


def test_decision(connection: DecisionConnection) -> AgentDecisionTestResult:
    """Test the decision model, writing nothing, through the Decisions endpoint or a
    minimal chat completion per kind."""
    if connection.kind == "chat":
        return _test_decision_chat(connection)
    return _test_decision_endpoint(connection)


def _test_decision_chat(connection: DecisionConnection) -> AgentDecisionTestResult:
    key = connection.api_key
    result = probe_model(Connection(connection.base_url, key), connection.model)
    if result.ok:
        return AgentDecisionTestResult(outcome="ok", status_code=None, message=None)
    outcome: Literal["key_rejected", "unreachable"] = (
        "key_rejected" if result.status in (401, 403) else "unreachable"
    )
    return AgentDecisionTestResult(
        outcome=outcome, status_code=result.status, message=_redact(result.message, key)
    )


def _test_decision_endpoint(connection: DecisionConnection) -> AgentDecisionTestResult:
    body = {
        "model": connection.model,
        "state": "Connection test.",
        "questions": {
            "check": {"type": "noul", "instructions": "Is this a connection test?"}
        },
    }
    key = connection.api_key
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with httpx.Client(timeout=10.0) as client:
            resp = client.post(connection.base_url, headers=headers, json=body)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        logger.warning(
            "Could not test the decision endpoint %s",
            connection.base_url,
            exc_info=True,
        )
        return AgentDecisionTestResult(
            outcome="unreachable",
            status_code=None,
            message=_redact(type(exc).__name__, key),
        )
    status = resp.status_code
    if resp.is_success:
        try:
            parsed = resp.json()
        except ValueError:
            parsed = None
        if _is_decision_answer(parsed):
            return AgentDecisionTestResult(outcome="ok", status_code=None, message=None)
        return AgentDecisionTestResult(
            outcome="unparseable",
            status_code=None,
            message="The endpoint did not return a decision answer",
        )
    text = refusal_text(resp.text)[:PROBE_MESSAGE_LIMIT] or f"HTTP {status}"
    outcome: Literal["key_rejected", "unreachable"] = (
        "key_rejected" if status in (401, 403) else "unreachable"
    )
    return AgentDecisionTestResult(
        outcome=outcome, status_code=status, message=_redact(text, key)
    )
