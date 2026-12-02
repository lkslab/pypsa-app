"""Seed a bucket with chunked blobs."""

import hashlib

from pypsa_app.backend.bucket.client import Bucket, ChunkList, Part


def put_chunked(bucket: Bucket, parts: list[bytes]) -> str:
    """Store `parts` as a chunked blob, returning the digest of their concatenation."""
    digest = hashlib.sha256(b"".join(parts)).hexdigest()
    for part in parts:
        bucket.put_bytes(f"objects/{hashlib.sha256(part).hexdigest()}", part)
    bucket.write_chunk_list(
        digest,
        ChunkList(
            size=sum(len(p) for p in parts),
            part_size=max(len(p) for p in parts),
            parts=tuple(Part(hashlib.sha256(p).hexdigest(), len(p)) for p in parts),
        ),
    )
    return digest
