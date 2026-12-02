"""S3 client for the shared content store bucket.

Blobs sit flat at ``objects/<digest>``. SigV4, path-style addressing.
"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from typing import TYPE_CHECKING

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError

if TYPE_CHECKING:
    from collections.abc import Iterator
    from pathlib import Path

    from pypsa_app.backend.settings import Settings

_READ_CHUNK = 1024 * 1024
_NOT_FOUND = {"404", "NoSuchKey", "NotFound"}


def _is_missing(exc: ClientError) -> bool:
    return str(exc.response.get("Error", {}).get("Code")) in _NOT_FOUND


def _key(digest: str) -> str:
    return f"objects/{digest}"


def _chunks_key(digest: str) -> str:
    return f"chunks/{digest}"


class BucketUnavailableError(Exception):
    """The bucket could not be reached or refused a write."""


@dataclass(frozen=True)
class Part:
    hash: str
    size: int


@dataclass(frozen=True)
class ChunkList:
    """The parts of a blob stored above the part size, in order."""

    size: int
    part_size: int
    parts: tuple[Part, ...]


class Bucket:
    def __init__(
        self,
        *,
        endpoint: str | None,
        name: str,
        access_key_id: str,
        secret_access_key: str,
        region: str,
        presign_seconds: int,
    ) -> None:
        self.name = name
        self._presign_seconds = presign_seconds
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key_id,
            aws_secret_access_key=secret_access_key,
            region_name=region,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    @classmethod
    def from_settings(cls, settings: Settings) -> Bucket | None:
        if not settings.store_bucket_enabled:
            return None
        name = settings.store_bucket_name
        key = settings.store_bucket_access_key_id
        secret = settings.store_bucket_secret_access_key
        if name is None or key is None or secret is None:
            msg = "store_bucket_enabled without all bucket settings"
            raise RuntimeError(msg)
        return cls(
            endpoint=settings.store_bucket_endpoint,
            name=name,
            access_key_id=key,
            secret_access_key=secret,
            region=settings.store_bucket_region,
            presign_seconds=settings.store_presign_seconds,
        )

    def _head_key(self, key: str) -> int | None:
        try:
            resp = self._client.head_object(Bucket=self.name, Key=key)
        except ClientError as exc:
            if _is_missing(exc):
                return None
            raise
        return int(resp["ContentLength"])

    def head(self, digest: str) -> int | None:
        """Size in bytes of the single object ``objects/<digest>``, or None."""
        return self._head_key(_key(digest))

    def head_blob(self, digest: str) -> int | None:
        """Blob size: the single object's, else the size its chunk list records."""
        size = self.head(digest)
        if size is not None:
            return size
        chunks = self.chunk_list(digest)
        return None if chunks is None else chunks.size

    def put_bytes(self, key: str, data: bytes) -> None:
        try:
            self._client.put_object(Bucket=self.name, Key=key, Body=data)
        except (ClientError, BotoCoreError) as exc:
            msg = f"the bucket refused a write to {key}"
            raise BucketUnavailableError(msg) from exc

    def get_bytes(self, key: str) -> bytes | None:
        try:
            resp = self._client.get_object(Bucket=self.name, Key=key)
        except ClientError as exc:
            if _is_missing(exc):
                return None
            raise
        body = resp["Body"]
        try:
            return bytes(body.read())
        finally:
            body.close()

    def list_keys(self, prefix: str) -> list[str]:
        keys: list[str] = []
        pages = self._client.get_paginator("list_objects_v2").paginate(
            Bucket=self.name, Prefix=prefix
        )
        for page in pages:
            keys.extend(obj["Key"] for obj in page.get("Contents", []))
        return keys

    def chunk_list(self, digest: str) -> ChunkList | None:
        raw = self.get_bytes(_chunks_key(digest))
        if raw is None:
            return None
        doc = json.loads(raw)
        return ChunkList(
            size=int(doc["size"]),
            part_size=int(doc["part_size"]),
            parts=tuple(Part(str(p["hash"]), int(p["size"])) for p in doc["parts"]),
        )

    def write_chunk_list(self, digest: str, chunks: ChunkList) -> None:
        doc = {
            "size": chunks.size,
            "part_size": chunks.part_size,
            "parts": [{"hash": p.hash, "size": p.size} for p in chunks.parts],
        }
        self.put_bytes(_chunks_key(digest), json.dumps(doc).encode())

    def iter_blob(self, digest: str) -> Iterator[bytes]:
        """The blob's bytes: the single object, else each part in order."""
        if self.head(digest) is not None:
            yield from self._iter_object(_key(digest))
            return
        chunks = self.chunk_list(digest)
        if chunks is None:
            msg = f"blob {digest} is not in the bucket"
            raise FileNotFoundError(msg)
        for part in chunks.parts:
            yield from self._iter_object(_key(part.hash))

    def _iter_object(self, key: str) -> Iterator[bytes]:
        try:
            body = self._client.get_object(Bucket=self.name, Key=key)["Body"]
        except ClientError as exc:
            if _is_missing(exc):
                msg = f"{key} is not in the bucket"
                raise FileNotFoundError(msg) from exc
            raise
        try:
            yield from body.iter_chunks(_READ_CHUNK)
        finally:
            body.close()

    def _presign(self, op: str, digest: str, **params: object) -> str:
        return str(
            self._client.generate_presigned_url(
                op,
                Params={"Bucket": self.name, "Key": _key(digest), **params},
                ExpiresIn=self._presign_seconds,
            )
        )

    def presign_get(self, digest: str) -> str:
        return self._presign("get_object", digest)

    def presign_put(self, digest: str) -> str:
        """A PUT URL that signs ``x-amz-checksum-sha256`` over ``digest``.

        The bucket refuses a body whose sha256 is not ``digest``.
        """
        checksum = base64.b64encode(bytes.fromhex(digest)).decode()
        return self._presign("put_object", digest, ChecksumSHA256=checksum)

    def delete(self, digest: str) -> None:
        self._client.delete_object(Bucket=self.name, Key=_key(digest))

    def download(self, digest: str, dest: Path) -> None:
        """Write the blob to `dest`, reassembling a chunked one."""
        if self.head(digest) is not None:
            try:
                self._client.download_file(self.name, _key(digest), str(dest))
            except ClientError as exc:
                if _is_missing(exc):
                    msg = f"blob {digest} is not in the bucket"
                    raise FileNotFoundError(msg) from exc
                raise
            return
        with dest.open("wb") as out:
            for piece in self.iter_blob(digest):
                out.write(piece)
