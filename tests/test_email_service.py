"""Unit tests for the SMTP notification service.

Every test mocks smtplib.SMTP so nothing touches the network. The message is
inspected as the EmailMessage handed to send_message.
"""

from email.message import EmailMessage
from smtplib import SMTPAuthenticationError, SMTPException
from unittest.mock import MagicMock

import pytest

import pypsa_app.backend.services.accounts.email as email_module
import pypsa_app.backend.settings as settings_module


@pytest.fixture
def smtp_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enable SMTP with a plain host so the SMTP (non-SSL) path is taken."""
    monkeypatch.setattr(settings_module.settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(settings_module.settings, "smtp_port", 587)
    monkeypatch.setattr(settings_module.settings, "smtp_username", None)
    monkeypatch.setattr(settings_module.settings, "smtp_password", None)
    monkeypatch.setattr(settings_module.settings, "smtp_use_tls", False)
    monkeypatch.setattr(
        settings_module.settings, "smtp_from_address", "noreply@test.local"
    )
    monkeypatch.setattr(settings_module.settings, "base_url", "http://app.test")


def _sent_message(smtp_cls: MagicMock) -> EmailMessage:
    """The EmailMessage passed to send_message on the mocked server."""
    server = smtp_cls.return_value
    server.send_message.assert_called_once()
    return server.send_message.call_args.args[0]


def test_notification_builds_and_sends_message(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    delivered = email_module.send_account_approved_email("alice", "alice@example.com")

    assert delivered is True
    smtp_cls.assert_called_once_with("smtp.test", 587, timeout=10)
    msg = _sent_message(smtp_cls)
    assert msg["To"] == "alice@example.com"
    assert msg["Subject"] == "Your account has been approved"
    assert "noreply@test.local" in msg["From"]
    html = msg.get_body(preferencelist=("html",)).get_content()
    assert "alice" in html
    assert "Sign in" in html
    assert "http://app.test" in html


def test_pending_notification_reaches_every_admin(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    delivered = email_module.send_new_user_pending_email(
        ["a@example.com", "b@example.com"], "bob"
    )

    assert delivered is True
    server = smtp_cls.return_value
    assert server.send_message.call_count == 2


def test_ssl_port_uses_smtp_ssl(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings_module.settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(settings_module.settings, "smtp_port", 465)
    monkeypatch.setattr(settings_module.settings, "smtp_username", None)
    monkeypatch.setattr(settings_module.settings, "smtp_password", None)
    monkeypatch.setattr(settings_module.settings, "base_url", "http://app.test")
    ssl_cls = MagicMock()
    plain_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP_SSL", ssl_cls)
    monkeypatch.setattr(email_module.smtplib, "SMTP", plain_cls)

    email_module.send_account_approved_email("alice", "alice@example.com")

    ssl_cls.assert_called_once_with("smtp.test", 465, timeout=10)
    plain_cls.assert_not_called()


def test_login_used_when_credentials_present(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings_module.settings, "smtp_host", "smtp.test")
    monkeypatch.setattr(settings_module.settings, "smtp_port", 587)
    monkeypatch.setattr(settings_module.settings, "smtp_use_tls", True)
    monkeypatch.setattr(settings_module.settings, "smtp_username", "user")
    monkeypatch.setattr(settings_module.settings, "smtp_password", "secret")
    monkeypatch.setattr(settings_module.settings, "base_url", "http://app.test")
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    email_module.send_account_approved_email("alice", "alice@example.com")

    server = smtp_cls.return_value
    server.starttls.assert_called_once()
    server.login.assert_called_once_with("user", "secret")


# --- disabled / guard paths ----------------------------------------------


def test_disabled_smtp_is_a_noop(monkeypatch: pytest.MonkeyPatch) -> None:
    """No smtp_host means SMTP is off, so nothing is sent and False returns."""
    monkeypatch.setattr(settings_module.settings, "smtp_host", None)
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    delivered = email_module.send_account_approved_email("alice", "alice@example.com")

    assert delivered is False
    smtp_cls.assert_not_called()


def test_approved_email_none_recipient_is_noop(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    delivered = email_module.send_account_approved_email("alice", None)

    assert delivered is False
    smtp_cls.assert_not_called()


def test_pending_email_no_admins_is_noop(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    smtp_cls = MagicMock()
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    delivered = email_module.send_new_user_pending_email([], "bob")

    assert delivered is False
    smtp_cls.assert_not_called()


# --- error contract -------------------------------------------------------


def test_generic_smtp_error_is_swallowed(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delivery failure is logged and returns False rather than raising."""
    smtp_cls = MagicMock()
    server = smtp_cls.return_value
    server.send_message.side_effect = SMTPException("boom")
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    delivered = email_module.send_account_approved_email("alice", "alice@example.com")

    assert delivered is False


def test_auth_error_is_reraised(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bad credentials are a deployment fault and must propagate."""
    smtp_cls = MagicMock()
    server = smtp_cls.return_value
    server.send_message.side_effect = SMTPAuthenticationError(535, b"bad creds")
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    with pytest.raises(SMTPAuthenticationError):
        email_module.send_account_approved_email("alice", "alice@example.com")


def test_transient_error_retries_then_gives_up(
    smtp_config: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """OSError retries up to max_retries+1 attempts, then returns False."""
    monkeypatch.setattr(email_module.time, "sleep", lambda _s: None)
    smtp_cls = MagicMock()
    server = smtp_cls.return_value
    server.send_message.side_effect = OSError("connection reset")
    monkeypatch.setattr(email_module.smtplib, "SMTP", smtp_cls)

    delivered = email_module.send_account_approved_email("alice", "alice@example.com")

    assert delivered is False
    # Default max_retries is 2, so three connections are attempted.
    assert smtp_cls.call_count == 3
