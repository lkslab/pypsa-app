# Threat model

What the assistant's execution path defends against and where the line is drawn. The
enforcement mechanics of project roles are in [authorization.md](authorization.md); this
document covers the agent side.

## Boundary

The microVM is the security boundary. Model-generated code (exec tool calls,
notebook cells) runs inside it under the `microvm` runtime, with
only the mounts the mount table grants. Anything the model can make a process do
is assumed to be hostile to the host, and the VM is what contains it.

The VMs live in the exec host (`python -m runner.exechost`), a credential-free process:
it holds no `DATABASE_URL`, `REDIS_URL` or backends file, and it alone
carries `/dev/kvm`. The api and worker reach it over HTTP with a bearer
`EXEC_HOST_SECRET`, and it confines every `cwd` to its projects root and enforces the
mount policy. `scripts/check_exec_host_isolation.py` enforces that split on the compose stacks.

`unsafe-process` is the documented fallback: tool calls run as plain subprocesses
with no boundary. It is for single-user local mode and trusted deployments, and it
is never a defense against model-generated code. The exec host still enforces
`MountPolicy` there by path: while a run is live in a workdir, `run` and `stream` are
refused outright and `write_text` is refused by path.

## Trusted worker

The worker is trusted like the api: it runs the assistant's loop in process, and the
agent's own Python tools (`src/pypsa_app/backend/agent/*_tools.py`) are trusted code, not model
output. Two rules bound it in code. No service acts without an `Access`: the agent resolves
a fresh one per call and passes it to the service, which checks the role. And the agent layer
imports nothing below services (the `agent-above-services` import contract), so it cannot
reach the database, models or auth directly. A worker limited to turns and cell runs (`WORKER_KINDS`) needs no backends
file and holds no cluster keys. Only code the model writes crosses into the sandbox.

## Write funnel

Every write an agent tool makes goes through `Executor.write_text`, or `stage` for
a command's inputs (which writes VM-shadowed scratch). That is the single write
policy, enforced by the exec host's `MountPolicy` in every executor. Under `microvm` the VM
mount table enforces it, so a path the policy refuses is also a path the VM cannot write;
under `unsafe-process` the path check refuses `.git/**` and `.pypsa-app/**` always, and
everything but `.pixi/**` and `.snakemake/**` while a run is live. Agent tools never write a project path
with host Python. The app-side writers (reports, artifacts, bundles, study closing) are
services the agent calls with the turn's `Access`, and each opens with a role check.
