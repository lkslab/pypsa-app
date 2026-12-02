"""Client for the app's shared store API, standard library only.

Imported by the storage plugin beside `__init__.py`, so it must not import
`pypsa_app` or `runner`.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import urllib.error
import urllib.request
from dataclasses import dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, BinaryIO

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
TIMEOUT = 30
_CHUNK = 1 << 20


class _PartReader(io.BufferedIOBase):
    """A read-only view of `length` bytes of `f` from its current position."""

    def __init__(self, f: BinaryIO, length: int) -> None:
        self._f = f
        self._left = length

    def readable(self) -> bool:
        return True

    def read(self, size: int | None = -1) -> bytes:
        if size is None or size < 0 or size > self._left:
            size = self._left
        data = self._f.read(size)
        self._left -= len(data)
        return data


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
        headers: dict[str, str] | None = None,
        auth: bool = False,
        expected: tuple[int, ...] = (200,),
    ) -> _Response:
        """Send `body` as JSON, or as is when it is bytes or a binary file."""
        headers = {"User-Agent": USER_AGENT, **(headers or {})}
        data = None
        if body is not None:
            if isinstance(body, (bytes, io.BufferedIOBase)):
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
        if state == "single":
            url = resp.get("url")
            if not isinstance(url, str):
                msg = "malformed upload response"
                raise Unreachable(msg)
            with source.open("rb") as f:
                self._put(url, digest, size, f)
            self._complete({"hash": digest, "size": size})
            return
        if state != "chunked":
            msg = f"unexpected upload state {state!r}"
            raise Unreachable(msg)
        part_size = resp.get("part_size")
        if (
            not isinstance(part_size, int)
            or isinstance(part_size, bool)
            or part_size <= 0
        ):
            msg = "malformed upload response"
            raise Unreachable(msg)
        self._upload_parts(digest, size, source, part_size)

    def _upload_parts(
        self, digest: str, size: int, source: Path, part_size: int
    ) -> None:
        """Hash `source` in parts, PUT the ones the bucket lacks, then complete."""
        parts: list[tuple[str, int]] = []
        with source.open("rb") as f:
            while True:
                h = hashlib.sha256()
                n = 0
                while n < part_size and (chunk := f.read(min(_CHUNK, part_size - n))):
                    h.update(chunk)
                    n += len(chunk)
                if n == 0:
                    break
                parts.append((h.hexdigest(), n))
        hashes = [h for h, _n in parts]
        urls = self._request(
            "POST",
            f"{self.base}/uploads/parts",
            body={"hash": digest, "size": size, "parts": hashes},
            auth=True,
        ).json()
        urls = urls.get("urls") if isinstance(urls, dict) else None
        if not isinstance(urls, list) or len(urls) != len(parts):
            msg = "malformed upload response"
            raise Unreachable(msg)
        with source.open("rb") as f:
            for (part_hash, part_len), url in zip(parts, urls, strict=True):
                if url is None:
                    f.seek(part_len, io.SEEK_CUR)
                    continue
                if not isinstance(url, str):
                    msg = "malformed upload response"
                    raise Unreachable(msg)
                self._put(url, part_hash, part_len, _PartReader(f, part_len))
        self._complete({"hash": digest, "size": size, "parts": hashes})

    def _complete(self, body: dict[str, Any]) -> None:
        self._request("POST", f"{self.base}/uploads/complete", body=body, auth=True)

    def _put(
        self,
        url: str,
        digest: str,
        size: int,
        body: bytes | BinaryIO | io.BufferedIOBase,
    ) -> None:
        """PUT `body` to a presigned URL, which refuses a body not hashing to
        `digest`."""
        checksum = base64.b64encode(bytes.fromhex(digest)).decode()
        headers = {
            "Content-Length": str(size),
            "x-amz-checksum-sha256": checksum,
        }
        try:
            self._request("PUT", url, body=body, headers=headers)
        except Refused as e:
            # A 422 is the store API's refusal, from the bucket it is an outage.
            raise Unreachable(str(e)) from e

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
