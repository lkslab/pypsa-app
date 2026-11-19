"""S3 client for the shared content store bucket.

Blobs sit flat at ``objects/<digest>``. SigV4, path-style addressing.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError

from pypsa_app.backend.errors import UnprocessableError

if TYPE_CHECKING:
    from pathlib import Path

    from pypsa_app.backend.settings import Settings

_BAD_UPLOAD = {"NoSuchUpload", "InvalidPart", "InvalidPartOrder", "EntityTooSmall"}
_NOT_FOUND = {"404", "NoSuchKey", "NotFound"}


def _key(digest: str) -> str:
    return f"objects/{digest}"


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

    def head(self, digest: str) -> int | None:
        """Object size in bytes, or None when absent."""
        try:
            resp = self._client.head_object(Bucket=self.name, Key=_key(digest))
        except ClientError as exc:
            if str(exc.response.get("Error", {}).get("Code")) in _NOT_FOUND:
                return None
            raise
        return int(resp["ContentLength"])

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
        return self._presign("put_object", digest)

    def start_multipart(self, digest: str) -> str:
        resp = self._client.create_multipart_upload(Bucket=self.name, Key=_key(digest))
        return str(resp["UploadId"])

    def presign_part(self, digest: str, upload_id: str, number: int) -> str:
        return self._presign(
            "upload_part", digest, UploadId=upload_id, PartNumber=number
        )

    def complete_multipart(
        self, digest: str, upload_id: str, parts: list[tuple[int, str]]
    ) -> None:
        try:
            self._client.complete_multipart_upload(
                Bucket=self.name,
                Key=_key(digest),
                UploadId=upload_id,
                MultipartUpload={
                    "Parts": [{"PartNumber": n, "ETag": etag} for n, etag in parts]
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in _BAD_UPLOAD:
                raise
            msg = "the multipart upload is unknown or its parts do not match"
            raise UnprocessableError(msg) from exc

    def abort_multipart(self, digest: str, upload_id: str) -> None:
        try:
            self._client.abort_multipart_upload(
                Bucket=self.name, Key=_key(digest), UploadId=upload_id
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") not in _BAD_UPLOAD:
                raise
            msg = "the multipart upload is unknown"
            raise UnprocessableError(msg) from exc

    def delete(self, digest: str) -> None:
        self._client.delete_object(Bucket=self.name, Key=_key(digest))

    def download(self, digest: str, dest: Path) -> None:
        self._client.download_file(self.name, _key(digest), str(dest))
