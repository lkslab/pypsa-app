"""Input validation utilities (paths, URLs) to prevent traversal and SSRF."""

import ipaddress
import logging
import socket
import urllib.parse
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, HttpUrl

from pypsa_app.backend.settings import settings

logger = logging.getLogger(__name__)


class InvalidPathError(Exception):
    """A path was refused. Carries the status the API layer should answer with.

    Not an HTTPException: a background flow loads networks through the same
    validation, and an HTTPException escaping there degrades to a generic
    "unexpected error" instead of saying what was wrong. main.py translates
    this one, the same way it translates SnakedispatchError.
    """

    def __init__(self, status_code: int, detail: str) -> None:
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _check_exists(path: Path) -> None:
    """Raise if path does not exist."""
    if not path.exists():
        raise InvalidPathError(404, f"File not found: {path.name}")


def validate_path(
    file_path: str | Path, base_dir: Path | None = None, *, must_exist: bool = False
) -> Path:
    """Validate file path is within base directory.

    An explicit base_dir is always enforced; that is the traversal guard on a
    caller-supplied relative path. The default admits the whole data dir, not
    just networks_path, so a local run output referenced in place from the
    snakedispatch scratch dir still loads.

    In local mode the default admits any path instead. There is one user, on
    their own machine, and the files they register live where they put them --
    containing them to the app's own storage would only refuse to read the file
    they just pointed at.
    """
    path = Path(file_path).resolve()
    if base_dir is None and settings.is_local:
        if must_exist:
            _check_exists(path)
        return path

    base_dir = base_dir or settings.data_dir_path

    try:
        path.relative_to(base_dir.resolve())
    except ValueError:
        logger.exception(
            "Path traversal attempt detected",
            extra={
                "file_path": str(file_path),
                "base_dir": str(base_dir),
                "resolved_path": str(path),
            },
        )
        raise InvalidPathError(
            403,
            "Access denied: Path outside allowed directory",
        ) from None

    if must_exist:
        _check_exists(path)

    return path


def is_http_git_url(url: str) -> bool:
    """Whether a workflow url is one the app is willing to clone.

    http(s) with a host, which rules out scp-style, file:// and git://. Shared
    by the workspace clone and the local clone-and-register, so both surfaces
    accept exactly the same set.
    """
    parsed = urllib.parse.urlparse(url)
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def validate_external_url(url: str) -> None:
    """Verify that url does not resolve to a private or reserved address.

    Raises ValueError with a user-safe message on failure.
    """
    parsed = urllib.parse.urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        msg = "URL has no hostname"
        raise ValueError(msg)

    try:
        infos = socket.getaddrinfo(hostname, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        msg = f"Cannot resolve hostname: {hostname}"
        raise ValueError(msg) from exc

    for _family, _type, _proto, _canon, sockaddr in infos:
        addr = ipaddress.ip_address(sockaddr[0])
        if (
            addr.is_private
            or addr.is_loopback
            or addr.is_link_local
            or addr.is_reserved
            or addr.is_multicast
        ):
            msg = "URLs pointing to internal or reserved networks are not allowed"
            raise ValueError(msg)


def _validate_external_url(url: HttpUrl) -> HttpUrl:
    validate_external_url(str(url))
    return url


ExternalHttpUrl = Annotated[HttpUrl, AfterValidator(_validate_external_url)]
"""HttpUrl that rejects private, loopback, and reserved networks (SSRF guard)."""
