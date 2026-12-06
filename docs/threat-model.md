# Threat model

What the assistant's execution path defends against and where the line is drawn. The
enforcement mechanics of project roles are in [authorization.md](authorization.md); this
document covers the agent side.

## Boundary

The microVM is the security boundary. Model-generated code (exec tool calls,
notebook cells) runs inside it under the `microvm` runtime, with
only the mounts the mount table grants. Anything the model can make a process do
is assumed to be hostile to the host, and the VM is what contains it.

Mounts keep microsandbox's default `STRICT` stat virtualization, so a symlink the guest
makes never becomes a host symlink. It lands as a regular file holding its target, marked
by the `user.msb.override_stat` xattr. Host readers decode these pseudo-symlinks
(`guest_stat`) under the same containment as real links: hub file reads in
`workdir.tree`, and the snapshot walk, which keeps only links into the tier.

The VMs live in the `exec-host` service, a credential-free process:
it holds no `DATABASE_URL`, `REDIS_URL` or backends file, and it alone
carries `/dev/kvm`. The api and worker reach it over HTTP with a bearer
`EXEC_HOST_SECRET`, and it confines every cwd to its projects root and enforces the mount policy. `make check-compose` enforces that split on the compose stacks.

`unsafe-process` is the documented fallback: tool calls run as plain subprocesses
with no boundary. It is for single-user local mode and trusted deployments, and it
is never a defense against model-generated code. The exec host still enforces
the mount policy there by path: while a run is live in a workdir, every call is refused
(`workdir_readonly`). Locally the subprocess environment is the app's own minus every
settings name and any variable ending `_KEY`, `_SECRET`, `_TOKEN` or `_PASSWORD`, so the
LLM key and database URL never reach a run or a tool call. Each turn also has a call
budget, a per-call and per-turn time limit and an output cap, which bound a runaway
script but are not a boundary.

## Run token

When a bucket is configured, each run gets a bearer token minted at submit. It
authorises only store pointer writes and uploads on behalf of that run. The app
keeps the sha256 of the token, never the token, so a database read does not leak
usable credentials. The token stays valid while the run is live and for
`RUN_TOKEN_GRACE` seconds after it finishes, then resolves to nothing. Inside
the grace, a token of a published or nothing-to-publish run can no longer commit
a snapshot version: proposals are taken only from live or pending runs. A run
token publishes snapshots only as proposals: the direct numbered publish is
refused for it. A run's
code can read its own token, so the scope is the limit: it cannot read private
data or act as a user, and the store reads need no credential. The shared cache
is not isolated between users: any run can write the first-writer-wins public
pointer for a cache key, and other users' runs then reuse it. Blob hashes are
verified on read, but the name-to-blob mapping is trusted, so a poisoned key
serves its blob to every later run that asks for that name.

## Bucket credentials and snapshots

Only the api and worker hold `STORE_BUCKET_*`, and the exec host never does (`make check-compose`
guards the split). A run VM and the model's code reach the bucket only through presigned URLs and
the run token routes. A snapshot is trusted data: a user with write access to a project publishes
files and a git bundle that the next workdir rebuild materialises on the hub, so project write
access already implies that content. Object names are content hashes the hub verifies on upload
(`x-amz-checksum-sha256`) and the materialiser re-checks, so a bucket cannot serve other bytes
under a name unnoticed. Anyone with bucket access can still read every project's content and delete
objects, which makes the bucket as sensitive as the database.
