"""The store contract of the snapshot library and its HTTP implementation.

Standard library only, like the storage plugin's client it mirrors.
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import re
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from http import HTTPStatus
from typing import TYPE_CHECKING, Any, BinaryIO, Literal, Protocol

if TYPE_CHECKING:
    from pathlib import Path

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
TIMEOUT = 30
_CHUNK = 1 << 20
# Cloudflare refuses the default Python-urllib agent (error 1010).
USER_AGENT = "pypsa-app-snapshot"


_HASH = re.compile(r"[0-9a-f]{64}")


def _row(f: dict[str, Any]) -> FileRow:
    """A snapshot row from the server, refusing paths that leave the workdir."""
    path, digest, mode = f["path"], f["hash"], f.get("mode")
    parts = path.split("/") if isinstance(path, str) else []
    if (
        not parts
        or path.startswith("/")
        or any(p in ("", ".", "..") for p in parts)
        or "\0" in path
        or "\\" in path
    ):
        msg = f"unsafe path in snapshot: {path!r}"
        raise ValueError(msg)
    if not isinstance(digest, str) or not _HASH.fullmatch(digest):
        msg = f"bad hash in snapshot for {path!r}"
        raise ValueError(msg)
    return FileRow(
        path,
        digest,
        int(f["size"]),
        f.get("mtime_ns"),
        None if mode is None else int(mode) & 0o777,
    )


class StoreError(Exception):
    """The store did not answer as the contract says."""


class BlobMissing(StoreError):  # noqa: N818
    """The store holds no blob for the hash."""


@dataclass(frozen=True)
class FileRow:
    path: str
    hash: str
    size: int
    mtime_ns: int | None
    mode: int | None


@dataclass(frozen=True)
class Header:
    version: int | None
    base_version: int
    bundle_hash: str | None = None
    refs_digest: str | None = None
    origin_url: str | None = None
    pinned_ref: str | None = None
    run_id: str | None = None
    message_id: str | None = None
    cause: str = "write"


@dataclass(frozen=True)
class Snapshot:
    header: Header
    files: list[FileRow]


@dataclass(frozen=True)
class Upload:
    state: Literal["present", "single", "chunked"]
    url: str | None = None
    part_size: int | None = None


class SnapshotStore(Protocol):
    def request_upload(self, hash: str, size: int) -> Upload: ...  # noqa: A002
    def request_parts(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str],
    ) -> list[str | None]: ...
    def complete_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str] | None,
    ) -> None: ...
    def publish(
        self, header: Header, files: list[FileRow]
    ) -> tuple[int, bool, bool]: ...
    def snapshot(self, version: int | None) -> Snapshot | None: ...
    def fetch(self, digest: str, dest: Path) -> None: ...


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


def put_part(url: str, path: Path, offset: int, length: int, digest: str) -> None:
    """PUT `length` bytes of `path` from `offset` to a presigned URL, which refuses a
    body not hashing to `digest`."""
    headers = {
        "User-Agent": USER_AGENT,
        "Content-Length": str(length),
        "x-amz-checksum-sha256": base64.b64encode(bytes.fromhex(digest)).decode(),
    }
    with path.open("rb") as f:
        f.seek(offset)
        request = urllib.request.Request(  # noqa: S310
            url, data=_PartReader(f, length), method="PUT", headers=headers
        )
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT):  # noqa: S310
                pass
        except urllib.error.HTTPError as e:
            msg = f"PUT {url}: unexpected status {e.code}"
            raise StoreError(msg) from e
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            msg = f"PUT {url}: {e}"
            raise StoreError(msg) from e


def part_hashes(path: Path, part_size: int) -> list[tuple[str, int]]:
    """The sha256 and length of each `part_size` part of `path`, in bounded memory."""
    parts: list[tuple[str, int]] = []
    with path.open("rb") as f:
        while True:
            h = hashlib.sha256()
            n = 0
            while n < part_size and (chunk := f.read(min(_CHUNK, part_size - n))):
                h.update(chunk)
                n += len(chunk)
            if n == 0:
                return parts
            parts.append((h.hexdigest(), n))


def _hostname(host: str) -> str:
    if host.startswith("["):
        return host.split("]", 1)[0] + "]"
    return host.rsplit(":", 1)[0] if host.count(":") == 1 else host


def base_url(host: str) -> str:
    scheme = "http" if _hostname(host) in LOOPBACK_HOSTS else "https"
    return f"{scheme}://{host}/api/v1/store"


class HttpStore:
    """The store routes of the app, authorised by a run token or a session token."""

    def __init__(self, host: str, token: str, project_id: str) -> None:
        self.token = token
        self.project_id = project_id
        self.base = base_url(host)

    def _request(
        self,
        method: str,
        url: str,
        body: Any = None,
        expected: tuple[int, ...] = (HTTPStatus.OK,),
        *,
        auth: bool = True,
    ) -> tuple[int, bytes]:
        headers = {"User-Agent": USER_AGENT}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if auth:
            headers["Authorization"] = f"Bearer {self.token}"
        request = urllib.request.Request(url, data=data, method=method, headers=headers)  # noqa: S310
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as resp:  # noqa: S310
                status, payload = resp.status, resp.read()
        except urllib.error.HTTPError as e:
            status, payload = e.code, e.read()
        except (urllib.error.URLError, OSError, http.client.HTTPException) as e:
            msg = f"{method} {url}: {e}"
            raise StoreError(msg) from e
        if status not in expected:
            msg = f"{method} {url}: unexpected status {status}"
            raise StoreError(msg)
        return status, payload

    def _json(self, payload: bytes) -> dict[str, Any]:
        try:
            out = json.loads(payload)
        except ValueError as e:
            msg = "the store answered with invalid JSON"
            raise StoreError(msg) from e
        if not isinstance(out, dict):
            msg = "malformed store response"
            raise StoreError(msg)
        return out

    def request_upload(self, hash: str, size: int) -> Upload:  # noqa: A002
        _, payload = self._request(
            "POST",
            f"{self.base}/uploads",
            {"hash": hash, "size": size},
        )
        resp = self._json(payload)
        state, url, part_size = (
            resp.get("state"),
            resp.get("url"),
            resp.get("part_size"),
        )
        if state == "present":
            return Upload("present")
        if state == "single" and isinstance(url, str):
            return Upload("single", url=url)
        if (
            state == "chunked"
            and isinstance(part_size, int)
            and not isinstance(part_size, bool)
            and part_size > 0
        ):
            return Upload("chunked", part_size=part_size)
        msg = f"malformed upload response {resp!r}"
        raise StoreError(msg)

    def request_parts(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str],
    ) -> list[str | None]:
        _, payload = self._request(
            "POST",
            f"{self.base}/uploads/parts",
            {"hash": hash, "size": size, "parts": parts},
        )
        urls = self._json(payload).get("urls")
        if (
            not isinstance(urls, list)
            or len(urls) != len(parts)
            or any(u is not None and not isinstance(u, str) for u in urls)
        ):
            msg = "malformed upload response"
            raise StoreError(msg)
        return urls

    def complete_upload(
        self,
        hash: str,  # noqa: A002
        size: int,
        parts: list[str] | None,
    ) -> None:
        body: dict[str, Any] = {"hash": hash, "size": size}
        if parts is not None:
            body["parts"] = parts
        self._request("POST", f"{self.base}/uploads/complete", body)

    def publish(self, header: Header, files: list[FileRow]) -> tuple[int, bool, bool]:
        """Propose ``files`` from ``header.base_version``; the hub merges and answers
        ``(version, written, merged)``."""
        body = {
            **{k: v for k, v in asdict(header).items() if k != "version"},
            "files": [asdict(f) for f in files],
        }
        _status, payload = self._request(
            "POST",
            f"{self.base}/projects/{self.project_id}/snapshots",
            body,
            (HTTPStatus.OK,),
        )
        resp = self._json(payload)
        try:
            return (
                int(resp["version"]),
                bool(resp["written"]),
                bool(resp["merged"]),
            )
        except (KeyError, TypeError, ValueError) as e:
            msg = "malformed publish response"
            raise StoreError(msg) from e

    def snapshot(self, version: int | None) -> Snapshot | None:
        which = "current" if version is None else str(version)
        status, payload = self._request(
            "GET",
            f"{self.base}/projects/{self.project_id}/snapshots/{which}",
            expected=(HTTPStatus.OK, HTTPStatus.NOT_FOUND),
        )
        if status == HTTPStatus.NOT_FOUND:
            return None
        resp = self._json(payload)
        try:
            version = int(resp["version"])
            header = Header(
                version=version,
                base_version=int(resp["base_version"]),
                bundle_hash=resp.get("bundle_hash"),
                refs_digest=resp.get("refs_digest"),
                origin_url=resp.get("origin_url"),
                pinned_ref=resp.get("pinned_ref"),
                run_id=resp.get("run_id"),
                message_id=resp.get("message_id"),
                cause=resp["cause"],
            )
            files = [_row(f) for f in resp["files"]]
        except (KeyError, TypeError, ValueError) as e:
            msg = "malformed snapshot response"
            raise StoreError(msg) from e
        return Snapshot(header, files)

    def fetch(self, digest: str, dest: Path) -> None:
        """Download the blob `digest` to `dest`, sending no credential."""
        request = urllib.request.Request(  # noqa: S310
            f"{self.base}/objects/{digest}", headers={"User-Agent": USER_AGENT}
        )
        try:
            with (
                urllib.request.urlopen(request, timeout=TIMEOUT) as resp,  # noqa: S310
                dest.open("wb") as out,
            ):
                while chunk := resp.read(_CHUNK):
                    out.write(chunk)
        except urllib.error.HTTPError as e:
            msg = f"GET objects/{digest}: status {e.code}"
            if e.code == HTTPStatus.NOT_FOUND:
                raise BlobMissing(msg) from e
            raise StoreError(msg) from e
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            msg = f"GET objects/{digest}: {e}"
            raise StoreError(msg) from e
