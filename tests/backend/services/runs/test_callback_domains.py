"""The callback allow-list: which hosts a run may notify."""

import pytest

from pypsa_app.backend.errors import UnprocessableError
from pypsa_app.backend.services.runs.callback import (
    check_callback_domain,
    is_allowed_callback_host,
)
from tests.support.settings import settings_override


@pytest.mark.parametrize(
    ("host", "allowed", "expected"),
    [
        ("example.com", ["example.com"], True),
        ("hooks.example.com", ["example.com"], True),
        ("evilexample.com", ["example.com"], False),
        ("", ["example.com"], False),
        ("example.com", [], False),
        ("hooks.myorg.dev", ["example.com", "myorg.dev"], True),
    ],
)
def test_is_allowed_callback_host(
    host: str,
    allowed: list[str],
    expected: bool,  # noqa: FBT001
) -> None:
    assert is_allowed_callback_host(host, allowed) is expected


def test_no_callback_url_is_always_accepted() -> None:
    settings_override(mode="server", callback_url_allowed_domains="")
    check_callback_domain(None)


def test_a_url_without_a_scheme_has_no_host_and_is_rejected() -> None:
    settings_override(mode="server", callback_url_allowed_domains="example.com")
    with pytest.raises(UnprocessableError) as exc:
        check_callback_domain("example.com/x")
    assert str(exc.value) == "callback_url host '' is not in the allowed domains"


def test_an_empty_allow_list_disables_callbacks() -> None:
    settings_override(mode="server", callback_url_allowed_domains="")
    with pytest.raises(UnprocessableError) as exc:
        check_callback_domain("https://example.com/x")
    assert str(exc.value) == "Callbacks are not enabled on this server"


def test_an_allowed_domain_matches_in_any_letter_case() -> None:
    settings_override(mode="server", callback_url_allowed_domains="Example.com")
    check_callback_domain("https://hooks.example.com/x")
