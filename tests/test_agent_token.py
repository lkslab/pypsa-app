"""Turn token signing."""

import uuid

import pytest

import pypsa_app.backend.settings as settings_module
from pypsa_app.backend.utils.agent_token import (
    _serializer,
    mint_turn_token,
    verify_turn_token,
)


def test_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "test-secret")
    user_id, turn_id = uuid.uuid4(), uuid.uuid4()
    token = mint_turn_token(user_id, turn_id)
    data = verify_turn_token(token)
    assert data is not None
    assert data.user_id == user_id
    assert data.turn_id == turn_id


def test_tampered_token_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "test-secret")
    token = mint_turn_token(uuid.uuid4(), uuid.uuid4())
    assert verify_turn_token(token[:-2] + "xx") is None


def test_wrong_secret_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "one")
    token = mint_turn_token(uuid.uuid4(), uuid.uuid4())
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "two")
    assert verify_turn_token(token) is None


def test_malformed_payload_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "agent_service_secret", "test-secret")
    token = _serializer().dumps(["not", "a", "dict"])
    assert verify_turn_token(token) is None
