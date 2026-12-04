"""An in-process fake of the app's store API with its own "presigned" blob URLs.

A `urllib.request.BaseHandler`, so it needs no socket: install it with
`urllib.request.install_opener(urllib.request.build_opener(fake))`. Any host
other than `fake.host` fails like a refused connection.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import urllib.error
import urllib.request
from email.message import Message
from typing import Any
from urllib.parse import urlparse
from urllib.response import addinfourl


def _read_body(data: object) -> bytes:
    """A request body as bytes, reading it when the client streams a file."""
    if isinstance(data, bytes):
        return data
    if isinstance(data, io.BufferedIOBase):
        return data.read()
    return b""


def _as_set(files: list[dict[str, Any]]) -> set[tuple[str, str, int]]:
    return {(f["path"], f["hash"], f["size"]) for f in files}


TOKEN = "run-token"
PROJECT = "11111111-1111-1111-1111-111111111111"


class FakeStoreApi(urllib.request.BaseHandler):
    """Serves the `/api/v1/store` contract and `/s3/...` blob URLs for `host`."""

    # Ahead of the stock HTTPHandler, which would open a real connection.
    handler_order = 100

    def __init__(self, token: str = "run-token", part_size: int = 1 << 30) -> None:
        self.host = "127.0.0.1:8000"
        self.token = token
        self.part_size = part_size
        # Single objects and parts by sha256.
        self.blobs: dict[str, bytes] = {}
        # Chunked blobs: digest to (size, part hashes).
        self.chunks: dict[str, tuple[int, list[str]]] = {}
        self.pointers: dict[str, list[dict[str, Any]]] = {}
        # (method, path, Authorization header or None)
        self.requests: list[tuple[str, str, str | None]] = []
        # The User-Agent of each request, urllib's default when the client sets none.
        self.agents: list[str | None] = []
        self.tamper: dict[str, bytes] = {}
        # Answer every request with this status, to simulate a failing server.
        self.fail: int | None = None
        # Answer every presigned PUT with this status, as a refusing bucket would.
        self.put_status: int | None = None
        # The x-amz-checksum-sha256 header of each presigned PUT.
        self.checksums: list[str | None] = []
        # Replaces the body of a non-"present" POST /uploads answer.
        self.upload_body: dict[str, Any] | None = None
        # Every body posted to the snapshots route, in order.
        self.snapshot_posts: list[dict[str, Any]] = []
        # Snapshots by project id: version-ordered headers with their files.
        self.snapshots: dict[str, list[dict[str, Any]]] = {}

    def published(self, digest: str) -> bool:
        """Whether a pointer names the blob, as the real server's public tier does."""
        files = [f for fs in self.pointers.values() for f in fs]
        files += [f for ss in self.snapshots.values() for s in ss for f in s["files"]]
        bundles = [s["bundle_hash"] for ss in self.snapshots.values() for s in ss]
        return digest in bundles or any(f["hash"] == digest for f in files)

    def blob_size(self, digest: str) -> int | None:
        """The size of a single or chunked blob, None when absent."""
        if digest in self.blobs:
            return len(self.blobs[digest])
        if digest in self.chunks:
            return self.chunks[digest][0]
        return None

    def blob_bytes(self, digest: str) -> bytes | None:
        if digest in self.blobs:
            return self.blobs[digest]
        if digest in self.chunks:
            return b"".join(self.blobs[h] for h in self.chunks[digest][1])
        return None

    def add_file(self, name: str, data: bytes, path: str = "") -> str:
        digest = hashlib.sha256(data).hexdigest()
        self.blobs[digest] = data
        self.pointers.setdefault(name, []).append(
            {"path": path, "hash": digest, "size": len(data)}
        )
        return digest

    def calls(self, method: str, prefix: str) -> list[tuple[str, str, str | None]]:
        return [r for r in self.requests if r[0] == method and r[1].startswith(prefix)]

    def http_open(self, req: urllib.request.Request) -> addinfourl:
        url = urlparse(req.full_url)
        if url.netloc != self.host:
            msg = f"connection refused: {url.netloc}"
            raise urllib.error.URLError(ConnectionRefusedError(msg))
        method = req.get_method()
        auth = req.get_header("Authorization")
        self.requests.append((method, url.path, auth))
        self.agents.append(req.get_header("User-agent"))
        body = _read_body(req.data)
        if self.fail is not None:
            return self._reply(req, self.fail)
        if url.path.startswith("/s3/"):
            return self._s3(req, method, url.path.removeprefix("/s3/"), body)
        store = "/api/v1/store/"
        if not url.path.startswith(store):
            return self._reply(req, 404)
        return self._api(req, method, url.path.removeprefix(store), auth, body)

    https_open = http_open

    @staticmethod
    def _reply(
        req: urllib.request.Request,
        status: int,
        body: Any = None,
        headers: dict[str, str] | None = None,
        raw: bytes | None = None,
    ) -> addinfourl:
        payload = raw if raw is not None else b""
        if body is not None:
            payload = json.dumps(body).encode()
        msg = Message()
        for key, value in (headers or {}).items():
            msg[key] = value
        msg["Content-Length"] = str(len(payload))
        resp = addinfourl(io.BytesIO(payload), msg, req.full_url, status)
        resp.msg = "fake"  # type: ignore[attr-defined]
        return resp

    def _s3(
        self, req: urllib.request.Request, method: str, digest: str, body: bytes
    ) -> addinfourl:
        if method == "PUT":
            checksum = req.get_header("X-amz-checksum-sha256")
            self.checksums.append(checksum)
            if self.put_status is not None:
                return self._reply(req, self.put_status)
            expected = base64.b64encode(hashlib.sha256(body).digest()).decode()
            if checksum != expected:
                return self._reply(req, 400, raw=b"<Code>BadDigest</Code>")
            self.blobs[digest] = body
            return self._reply(req, 200)
        if digest in self.blobs:
            return self._reply(
                req, 200, raw=self.tamper.get(digest, self.blobs[digest])
            )
        return self._reply(req, 404)

    def _api(
        self,
        req: urllib.request.Request,
        method: str,
        rest: str,
        auth: str | None,
        body: bytes,
    ) -> addinfourl:
        if method == "GET" and rest.startswith("pointers/"):
            name = rest.removeprefix("pointers/")
            if name not in self.pointers:
                return self._reply(req, 404)
            return self._reply(
                req, 200, {"files": self.pointers[name], "created_at": "2026-01-01"}
            )
        if method == "GET" and rest.startswith("objects/"):
            digest = rest.removeprefix("objects/")
            if self.blob_size(digest) is None or not self.published(digest):
                return self._reply(req, 404)
            if digest in self.chunks:
                return self._reply(req, 200, raw=self.blob_bytes(digest))
            location = f"http://{self.host}/s3/{digest}"
            return self._reply(req, 307, headers={"Location": location})
        if method in ("PUT", "POST") and auth != f"Bearer {self.token}":
            return self._reply(req, 401, {"detail": "token"})
        if rest.startswith("projects/"):
            if auth != f"Bearer {self.token}":
                return self._reply(req, 401, {"detail": "token"})
            return self._snapshots(req, method, rest.removeprefix("projects/"), body)
        if method == "PUT" and rest.startswith("pointers/"):
            return self._put_pointer(req, rest.removeprefix("pointers/"), body)
        if method == "POST" and rest == "uploads":
            return self._upload(req, json.loads(body))
        if method == "POST" and rest == "uploads/parts":
            return self._parts(req, json.loads(body))
        if method == "POST" and rest == "uploads/complete":
            return self._complete(req, json.loads(body))
        return self._reply(req, 404)

    def _put_pointer(
        self, req: urllib.request.Request, name: str, body: bytes
    ) -> addinfourl:
        files = json.loads(body)["files"]
        for f in files:
            if self.blob_size(f["hash"]) != f["size"]:
                return self._reply(req, 422, {"detail": "blob"})
        if name in self.pointers:
            if _as_set(self.pointers[name]) == _as_set(files):
                return self._reply(req, 200, {"written": False})
            return self._reply(req, 409)
        self.pointers[name] = files
        return self._reply(req, 200, {"written": True})

    def _upload(self, req: urllib.request.Request, body: dict) -> addinfourl:
        digest, size = body["hash"], body["size"]
        stored = self.blob_size(digest)
        if stored == size:
            return self._reply(req, 200, {"state": "present"})
        if stored is not None and self.published(digest):
            return self._reply(req, 422, {"detail": "published at another size"})
        if self.upload_body is not None:
            return self._reply(req, 200, self.upload_body)
        if size > self.part_size:
            return self._reply(
                req, 200, {"state": "chunked", "part_size": self.part_size}
            )
        url = f"http://{self.host}/s3/{digest}"
        return self._reply(req, 200, {"state": "single", "url": url})

    def _parts(self, req: urllib.request.Request, body: dict) -> addinfourl:
        if len(body["parts"]) != -(-body["size"] // self.part_size):
            return self._reply(req, 422, {"detail": "part count"})
        urls = [
            None if h in self.blobs else f"http://{self.host}/s3/{h}"
            for h in body["parts"]
        ]
        return self._reply(req, 200, {"urls": urls})

    def _complete(self, req: urllib.request.Request, body: dict) -> addinfourl:
        digest, size, parts = body["hash"], body["size"], body.get("parts")
        if parts is not None:
            sizes = [len(self.blobs.get(h, b"")) for h in parts]
            full = all(n == self.part_size for n in sizes[:-1])
            if (
                any(h not in self.blobs for h in parts)
                or not full
                or sum(sizes) != size
                or hashlib.sha256(b"".join(self.blobs[h] for h in parts)).hexdigest()
                != digest
            ):
                return self._reply(req, 422)
            if self.blob_size(digest) != size:
                self.chunks[digest] = (size, list(parts))
            return self._reply(req, 200, {"state": "present"})
        if self.blob_size(digest) != size:
            if not self.published(digest):
                self.blobs.pop(digest, None)
            return self._reply(req, 422)
        return self._reply(req, 200, {"state": "present"})

    def _snapshots(
        self, req: urllib.request.Request, method: str, rest: str, body: bytes
    ) -> addinfourl:
        project, _, tail = rest.partition("/snapshots")
        tail = tail.removeprefix("/")
        history = self.snapshots.setdefault(project, [])
        if method == "POST" and not tail:
            return self._publish_snapshot(req, history, json.loads(body))
        if method != "GET":
            return self._reply(req, 404)
        if tail == "current":
            found = history[-1] if history else None
        else:
            found = next((s for s in history if str(s["version"]) == tail), None)
        if found is None:
            return self._reply(req, 404)
        return self._reply(req, 200, {"project_id": project, **found})

    def _publish_snapshot(
        self, req: urllib.request.Request, history: list[dict[str, Any]], body: dict
    ) -> addinfourl:
        self.snapshot_posts.append(body)
        for f in body["files"]:
            if self.blob_size(f["hash"]) != f["size"]:
                return self._reply(req, 422, {"detail": "blob"})
        if "version" not in body:
            # A proposal: the fake never merges, it appends unless nothing changed.
            merged = body["base_version"] != len(history)
            if history and _snapshot_key(history[-1]) == _snapshot_key(body):
                last = history[-1]["version"]
                return self._reply(
                    req, 200, {"version": last, "written": False, "merged": merged}
                )
            version = len(history) + 1
            history.append(
                {**body, "version": version, "created_at": "2026-01-01T00:00:00Z"}
            )
            return self._reply(
                req, 200, {"version": version, "written": True, "merged": merged}
            )
        version = body["version"]
        same = next((s for s in history if s["version"] == version), None)
        if same is not None:
            if _snapshot_key(same) == _snapshot_key(body):
                return self._reply(req, 200, {"version": version, "written": False})
            return self._reply(req, 409, {"code": "snapshot_conflict"})
        if version != len(history) + 1:
            return self._reply(req, 409, {"code": "snapshot_conflict"})
        if history and _snapshot_key(history[-1]) == _snapshot_key(body):
            return self._reply(
                req, 200, {"version": history[-1]["version"], "written": False}
            )
        history.append({**body, "created_at": "2026-01-01T00:00:00Z"})
        return self._reply(req, 200, {"version": version, "written": True})


def _snapshot_key(snapshot: dict[str, Any]) -> tuple[Any, frozenset]:
    files = frozenset(
        (f["path"], f["hash"], f["size"], f.get("mtime_ns"), f.get("mode"))
        for f in snapshot["files"]
    )
    return snapshot.get("refs_digest"), files
