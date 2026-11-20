"""An in-process fake of the app's store API with its own "presigned" blob URLs.

A `urllib.request.BaseHandler`, so it needs no socket: install it with
`urllib.request.install_opener(urllib.request.build_opener(fake))`. Any host
other than `fake.host` fails like a refused connection.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import urllib.error
import urllib.request
from email.message import Message
from typing import Any
from urllib.parse import parse_qs, urlparse
from urllib.response import addinfourl


def _as_set(files: list[dict[str, Any]]) -> set[tuple[str, str, int]]:
    return {(f["path"], f["hash"], f["size"]) for f in files}


class FakeStoreApi(urllib.request.BaseHandler):
    """Serves the `/api/v1/store` contract and `/s3/...` blob URLs for `host`."""

    # Ahead of the stock HTTPHandler, which would open a real connection.
    handler_order = 100

    def __init__(self, token: str = "run-token", part_size: int = 1 << 20) -> None:
        self.host = "127.0.0.1:8000"
        self.token = token
        self.part_size = part_size
        self.blobs: dict[str, bytes] = {}
        self.pointers: dict[str, list[dict[str, Any]]] = {}
        self.parts: dict[str, dict[int, bytes]] = {}
        # (method, path, Authorization header or None)
        self.requests: list[tuple[str, str, str | None]] = []
        # The User-Agent of each request, urllib's default when the client sets none.
        self.agents: list[str | None] = []
        self.tamper: dict[str, bytes] = {}
        # Answer every request with this status, to simulate a failing server.
        self.fail: int | None = None
        # Replaces the body of a non-"present" POST /uploads answer.
        self.upload_body: dict[str, Any] | None = None

    def published(self, digest: str) -> bool:
        """Whether a pointer names the blob, as the real server's public tier does."""
        return any(f["hash"] == digest for fs in self.pointers.values() for f in fs)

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
        body = req.data if isinstance(req.data, bytes) else b""
        if self.fail is not None:
            return self._reply(req, self.fail)
        if url.path.startswith("/s3/"):
            return self._s3(req, method, url.path.removeprefix("/s3/"), url.query, body)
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
        self,
        req: urllib.request.Request,
        method: str,
        digest: str,
        query: str,
        body: bytes,
    ) -> addinfourl:
        params = parse_qs(query)
        if method == "PUT":
            if "part" in params:
                number = int(params["part"][0])
                self.parts.setdefault(params["upload"][0], {})[number] = body
                etag = hashlib.md5(body).hexdigest()
                return self._reply(req, 200, headers={"ETag": f'"{etag}"'})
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
            if digest not in self.blobs or not self.published(digest):
                return self._reply(req, 404)
            location = f"http://{self.host}/s3/{digest}"
            return self._reply(req, 307, headers={"Location": location})
        if method in ("PUT", "POST") and auth != f"Bearer {self.token}":
            return self._reply(req, 401, {"detail": "token"})
        if method == "PUT" and rest.startswith("pointers/"):
            return self._put_pointer(req, rest.removeprefix("pointers/"), body)
        if method == "POST" and rest == "uploads":
            return self._upload(req, json.loads(body))
        if method == "POST" and rest == "uploads/complete":
            return self._complete(req, json.loads(body))
        return self._reply(req, 404)

    def _put_pointer(
        self, req: urllib.request.Request, name: str, body: bytes
    ) -> addinfourl:
        files = json.loads(body)["files"]
        for f in files:
            if len(self.blobs.get(f["hash"], b"")) != f["size"]:
                return self._reply(req, 422, {"detail": "blob"})
        if name in self.pointers:
            if _as_set(self.pointers[name]) == _as_set(files):
                return self._reply(req, 200, {"written": False})
            return self._reply(req, 409)
        self.pointers[name] = files
        return self._reply(req, 200, {"written": True})

    def _upload(self, req: urllib.request.Request, body: dict) -> addinfourl:
        digest, size = body["hash"], body["size"]
        if digest in self.blobs and len(self.blobs[digest]) == size:
            return self._reply(req, 200, {"state": "present"})
        if digest in self.blobs and self.published(digest):
            return self._reply(req, 422, {"detail": "published at another size"})
        if self.upload_body is not None:
            return self._reply(req, 200, self.upload_body)
        if size < self.part_size:
            url = f"http://{self.host}/s3/{digest}"
            return self._reply(req, 200, {"state": "single", "url": url})
        upload_id = f"up-{digest[:8]}"
        urls = [
            f"http://{self.host}/s3/{digest}?upload={upload_id}&part={n}"
            for n in range(1, math.ceil(size / self.part_size) + 1)
        ]
        return self._reply(
            req,
            200,
            {
                "state": "multipart",
                "upload_id": upload_id,
                "part_size": self.part_size,
                "urls": urls,
            },
        )

    def _complete(self, req: urllib.request.Request, body: dict) -> addinfourl:
        if body["upload_id"] is not None and self.published(body["hash"]):
            self.parts.pop(body["upload_id"], None)
        elif body["upload_id"] is not None:
            parts = self.parts.get(body["upload_id"], {})
            self.blobs[body["hash"]] = b"".join(
                parts[p["number"]] for p in body["parts"]
            )
        if len(self.blobs.get(body["hash"], b"")) != body["size"]:
            if not self.published(body["hash"]):
                self.blobs.pop(body["hash"], None)
            return self._reply(req, 422)
        return self._reply(req, 200, {"state": "present"})
