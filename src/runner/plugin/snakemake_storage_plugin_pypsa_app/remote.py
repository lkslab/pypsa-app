"""Client for the app's shared store API, standard library only.

Imported by the storage plugin beside `__init__.py`, so it must not import
`pypsa_app` or `runner`.
"""

from __future__ import annotations

import http.client
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
TIMEOUT = 30
_CHUNK = 1 << 20
# Cloudflare refuses the default Python-urllib agent (error 1010).
USER_AGENT = "snakemake-storage-plugin-pypsa-app"


class Unreachable(Exception):  # noqa: N818
    """The store did not answer as the contract says."""


class Refused(Exception):  # noqa: N818
    """A healthy store refused this request (a 422), so only this output is skipped."""


class BlobMissing(Exception):  # noqa: N818
    """The store holds no blob for the hash (a 404), which is a miss, not an outage."""


@dataclass(frozen=True)
class Entry:
    path: str
    hash: str
    size: int


def _hostname(host: str) -> str:
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def base_url(host: str) -> str:
    scheme = "http" if _hostname(host) in LOOPBACK_HOSTS else "https"
    return f"{scheme}://{host}/api/v1/store"


class _Response:
    def __init__(self, status: int, body: bytes, headers: Any) -> None:
        self.status = status
        self.body = body
        self.headers = headers

    def json(self) -> Any:
        try:
            return json.loads(self.body)
        except ValueError as e:
            msg = "the store answered with invalid JSON"
            raise Unreachable(msg) from e


class StoreClient:
    def __init__(self, host: str, token: str | None) -> None:
        self.host = host
        self.token = token
        self.base = base_url(host)

    def _request(
        self,
        method: str,
        url: str,
        *,
        body: Any = None,
        auth: bool = False,
        expected: tuple[int, ...] = (200,),
    ) -> _Response:
        headers = {"User-Agent": USER_AGENT}
        data = None
        if body is not None:
            if isinstance(body, bytes):
                data = body
            else:
                data = json.dumps(body).encode()
                headers["Content-Type"] = "application/json"
        if auth and self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:  # noqa: S310
                status, payload, hdrs = resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as e:
            status, payload, hdrs = e.code, e.read(), e.headers
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            msg = f"{method} {url}: {e}"
            raise Unreachable(msg) from e
        if status == HTTPStatus.UNPROCESSABLE_ENTITY and status not in expected:
            msg = f"{method} {url}: refused with status {status}"
            raise Refused(msg)
        if status not in expected:
            msg = f"{method} {url}: unexpected status {status}"
            raise Unreachable(msg)
        return _Response(status, payload, hdrs)

    def lookup(self, name: str) -> list[Entry] | None:
        resp = self._request(
            "GET",
            f"{self.base}/pointers/{name}",
            expected=(HTTPStatus.OK, HTTPStatus.NOT_FOUND),
        )
        if resp.status == HTTPStatus.NOT_FOUND:
            return None
        try:
            return [
                Entry(f["path"], f["hash"], int(f["size"]))
                for f in resp.json()["files"]
            ]
        except (KeyError, TypeError, ValueError) as e:
            msg = f"malformed pointer for {name}"
            raise Unreachable(msg) from e

    def fetch(self, digest: str, dest: Path) -> None:
        """Download the blob `digest` to `dest`, sending no credential.

        Network failures raise `Unreachable`, local file errors stay `OSError`.
        """
        with dest.open("wb") as out:
            for chunk in self._blob_chunks(digest):
                out.write(chunk)

    def _blob_chunks(self, digest: str) -> Iterator[bytes]:
        request = urllib.request.Request(  # noqa: S310
            f"{self.base}/objects/{digest}", headers={"User-Agent": USER_AGENT}
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:  # noqa: S310
                while chunk := resp.read(_CHUNK):
                    yield chunk
        except urllib.error.HTTPError as e:
            if e.code == HTTPStatus.NOT_FOUND:
                msg = f"GET objects/{digest}: not found"
                raise BlobMissing(msg) from e
            msg = f"GET objects/{digest}: unexpected status {e.code}"
            raise Unreachable(msg) from e
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            msg = f"GET objects/{digest}: {e}"
            raise Unreachable(msg) from e

    def upload(self, digest: str, size: int, source: Path) -> None:
        resp = self._request(
            "POST",
            f"{self.base}/uploads",
            body={"hash": digest, "size": size},
            auth=True,
        ).json()
        if not isinstance(resp, dict):
            msg = "malformed upload response"
            raise Unreachable(msg)
        state = resp.get("state")
        if state == "present":
            return
        parts: list[dict[str, Any]] = []
        upload_id = None
        try:
            if state == "single":
                self._put(resp["url"], source, 0, size)
            elif state == "multipart":
                upload_id = resp["upload_id"]
                part_size = int(resp["part_size"])
                for number, url in enumerate(resp["urls"], start=1):
                    offset = (number - 1) * part_size
                    length = min(part_size, size - offset)
                    parts.append(
                        {
                            "number": number,
                            "etag": self._put(url, source, offset, length),
                        }
                    )
            else:
                msg = f"unexpected upload state {state!r}"
                raise Unreachable(msg)
        except (KeyError, TypeError, ValueError, AttributeError) as e:
            msg = "malformed upload response"
            raise Unreachable(msg) from e
        self._request(
            "POST",
            f"{self.base}/uploads/complete",
            body={
                "hash": digest,
                "size": size,
                "upload_id": upload_id,
                "parts": parts,
            },
            auth=True,
        )

    def _put(self, url: str, source: Path, offset: int, length: int) -> str:
        """PUT `length` bytes of `source` from `offset` to a presigned URL."""
        with source.open("rb") as f:
            f.seek(offset)
            data = f.read(length)
        resp = self._request("PUT", url, body=data)
        return str(resp.headers.get("ETag", ""))

    def write_pointer(self, name: str, entries: list[Entry]) -> bool:
        resp = self._request(
            "PUT",
            f"{self.base}/pointers/{name}",
            body={
                "files": [
                    {"path": e.path, "hash": e.hash, "size": e.size} for e in entries
                ]
            },
            auth=True,
            expected=(HTTPStatus.OK, HTTPStatus.CONFLICT),
        )
        if resp.status == HTTPStatus.CONFLICT:
            return False
        return bool(resp.json().get("written"))
