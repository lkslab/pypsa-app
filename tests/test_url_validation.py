"""The SSRF guard behind callback URLs.

validate_external_url is the only thing standing between a caller-supplied
callback URL and a request into the internal network. Resolution is faked at
socket.getaddrinfo so no test touches DNS.
"""

import socket

import pytest

from pypsa_app.backend.utils import validation as validation_module
from pypsa_app.backend.utils.validation import validate_external_url


def resolve_to(monkeypatch: pytest.MonkeyPatch, address: str) -> None:
    def fake_getaddrinfo(*_args: object, **_kwargs: object) -> list:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, 0))]

    monkeypatch.setattr(validation_module.socket, "getaddrinfo", fake_getaddrinfo)


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "192.168.1.5", "169.254.169.254", "224.0.0.1"],
    ids=["loopback", "private-10", "private-192", "link-local-metadata", "multicast"],
)
def test_internal_addresses_are_refused(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    resolve_to(monkeypatch, address)

    with pytest.raises(ValueError, match="internal or reserved"):
        validate_external_url("https://evil.example.com/callback")


def test_a_public_address_passes(monkeypatch: pytest.MonkeyPatch) -> None:
    resolve_to(monkeypatch, "93.184.216.34")

    validate_external_url("https://example.com/callback")


def test_one_internal_record_among_public_ones_refuses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DNS rebinding style answers: every record must be external."""

    def fake_getaddrinfo(*_args: object, **_kwargs: object) -> list:
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ]

    monkeypatch.setattr(validation_module.socket, "getaddrinfo", fake_getaddrinfo)

    with pytest.raises(ValueError, match="internal or reserved"):
        validate_external_url("https://evil.example.com/callback")


def test_a_url_without_a_hostname_is_refused() -> None:
    with pytest.raises(ValueError, match="URL has no hostname"):
        validate_external_url("not-a-url")


def test_an_unresolvable_hostname_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def failing_getaddrinfo(*_args: object, **_kwargs: object) -> list:
        raise socket.gaierror

    monkeypatch.setattr(validation_module.socket, "getaddrinfo", failing_getaddrinfo)

    with pytest.raises(ValueError, match="Cannot resolve hostname"):
        validate_external_url("https://no-such-host.example/x")
