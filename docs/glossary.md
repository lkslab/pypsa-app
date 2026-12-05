# Glossary

The words the store, the cluster tier and the run lifecycle use. Each term is defined once here
and the other docs link to it.

## Store

The content-addressed storage a deployment shares: blobs named by their SHA-256, plus the
snapshots that list them. In server mode the store lives in the bucket. The layout is in
[backends.md](backends.md#the-bucket-layout).

## Bucket

The S3-compatible object bucket that holds the store. A server deployment requires one. Local
mode has none, so it keeps no snapshots and runs on the older stage and collect path.

## Site tier

The content-addressed directory a compute site keeps next to its work: the hub's store directory
on the hub, `<remote_root>/.cache` on a Slurm cluster. Files a site materialises or produces
sit there as blobs and the workdir links into them, so a blob is held once per site.

## Snapshot

One version of a project's tree: every file by path, content hash, size, mtime and mode, plus a
git bundle of the checkout's history. A snapshot holds no bytes itself, only names of blobs.

## Pointer

A small file in the output cache's `index/` that names the blob a cached rule output has. A
cache hit links the output to that blob instead of copying it.

## Output cache

The shared cache of rule outputs keyed by the rule's inputs. A hit skips the rule and links its
outputs from the site tier. See [the shared output cache](backends.md#the-shared-output-cache).

## Proposal

What a site sends after a run: the run's tree as a snapshot against the version the site started
from, plus the blobs the bucket does not hold yet. The hub merges a proposal into the project's
current version by path ownership and answers with the version that results. A proposal that
cannot be delivered stays pending and is retried. A run token proposes only while its run is live
or its proposal is still pending (`published` false); a token of any other run is refused with 403.

## Version

A snapshot's number within its project. The next version is always the current one plus 1. A
proposal carries the version it started from, so a merge shows as a gap between that and the
version it produced.
