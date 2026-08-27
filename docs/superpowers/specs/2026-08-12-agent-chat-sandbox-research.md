# Agent chat tab with sandboxed code execution — research and architecture proposal

Status: research, not a plan. Written 2026-08-12. Sources: web research (current as of Aug 2026) plus a codebase integration survey. A future implementation plan should live in `docs/superpowers/plans/`.

## What we are building

A new in-app AI agent, opened as a chat tab, that can:

- converse with the user about their networks and runs
- execute arbitrary code (Python, plots, small scripts) in a per-session sandbox it fully controls
- clone any Snakedispatch workflow repo (e.g. pypsa-eur) into that sandbox and poke at it
- write reports as first-class app objects (the existing `Report` model)
- return files, plots, and artifacts into the chat

This is deliberately **separate from Snakedispatch**. Snakedispatch stays the engine for real solve runs on real backends. The agent sandbox is scratch compute for exploration and analysis, where the threat model is "the LLM or the user is adversarial and the code is arbitrary". Everything self-hosted, safe by construction.

Comparable products: Claude.ai analysis tool / code execution, ChatGPT Code Interpreter, E2B-backed agents.

---

## 1. Executive summary of the recommendation

```
React SPA (assistant tab, SSE)
   │
FastAPI  ──►  chat routes + agent turn as a queued task (Celery / in-memory)
   │              │ agent loop (PydanticAI, BYOK) + curated function tools
   │              │ events ──► Redis Stream ──► SSE endpoint (replay + tail)
   │              ▼
   │         SandboxClient (httpx, mirrors SnakedispatchClient)
   ▼              ▼
sandbox-service (new sibling container, owns Docker API on a filtered socket proxy)
   │  creates one sandbox container per chat session:
   │    runtime: gVisor (runsc), cap-drop ALL, read-only rootfs, cgroup limits
   │    network: internal-only + egress allowlist proxy (github, pypi)
   │    image: prebaked pypsa/scientific stack + pypsa-eur reference clone
   │    inside: thin exec daemon (Jupyter kernel or FastAPI action server)
   │    /outputs volume harvested by the service, never app storage mounted in
   ▼
per-session sandbox (lazy create, idle timeout, warm pool)
```

Ten decisions, one line each:

1. **Isolation runtime: gVisor (`runsc`)**. Strongest boundary that works without KVM on a rented VPS, one-line compose change, proven for exactly this workload (Modal, Google Cloud Run, OpenAI and Claude.ai code interpreters run on it).
2. **Sandbox orchestration: a new sibling HTTP service**, mirroring the Snakedispatch precedent (client class, registry, `*_BACKENDS` setting). The app never touches the Docker socket.
3. **Sandbox lifecycle: one sandbox per chat session**, created lazily on first code execution, killed after idle timeout, small warm pool for latency.
4. **In-sandbox protocol: a stateful kernel/daemon**, not stateless exec. Jupyter kernel protocol gives streaming stdout and rich MIME (PNG plots) for free.
5. **Network: default deny plus an egress allowlist proxy** (github.com, pypi.org, files.pythonhosted.org). Prebake dependencies so the allowlist stays tiny.
6. **Agent loop: PydanticAI v2** (MIT, model-agnostic, FastAPI-native) if users bring their own API keys across providers. Claude Agent SDK instead if Claude-only is acceptable.
7. **Tools: curated function tools calling the service layer directly** (statistics, run code, read workflow file, save report). No MCP indirection in-process, no OpenAPI auto-conversion.
8. **Turns: stateless Celery tasks** through the existing `queue_task` rail. The sandbox is the only long-lived per-session resource. Events go through a Redis Stream so streams are resumable and the agent survives a closed tab.
9. **Transport: SSE**, reusing the existing `useEventSource` + `StreamingResponse` patterns already proven by run logs.
10. **Reports: the agent calls a `save_report` tool emitting `ReportContent` blocks**, validated by the existing discriminated-union schema at the API boundary. Arbitrary matplotlib PNGs as chat attachments are the fallback.

---

## 2. Isolation landscape (why gVisor)

Containers alone are a resource mechanism, not a security boundary. The 2024–2026 escape classes (runc "Leaky Vessels" CVE-2024-21626, NVIDIA toolkit CVE-2025-23266, Ubuntu userns bypasses) all defeat hardened plain Docker and are all neutralized by a userspace kernel (gVisor) or a microVM.

The decisive constraint: **microVMs (Firecracker, Kata, libkrun/microsandbox, E2B) hard-require `/dev/kvm`**. On a rented VPS that means nested virtualization must be exposed by the provider, which is often not the case (Hetzner Cloud standard VPS: no). gVisor's `systrap` platform runs anywhere.

| Option | Isolation | Works without KVM | Overhead | Ops effort | Verdict |
|---|---|---|---|---|---|
| gVisor (runsc) | High (userspace kernel, host sees ~60 syscalls) | **Yes** | 10–30 %, mostly I/O | Low (`runtime: runsc` per service) | **Recommended** |
| Firecracker / Kata / microsandbox | Highest (hardware VM) | No | Very low | Medium–high | Upgrade path if KVM confirmed or on dedicated metal |
| Hardened runc (seccomp, AppArmor, cap-drop, userns, read-only) | Medium | Yes | ~0 % | Low–medium | Keep as defense in depth inside gVisor, never as the boundary |
| nsjail / bubblewrap (Anthropic srt model) | Medium | Yes | ~0 % | Medium | Optional inner layer; Anthropic itself labels srt "not a hard boundary" |
| Pyodide / WASM | High | Yes | — | — | **Ruled out**: no subprocess (`git clone`), no sockets, no native wheels/solvers |
| Docker Sandboxes (Docker Inc., 2026) | High on macOS, container-grade on Linux | Yes | — | — | Ruled out, Desktop-oriented and Linux still container-based |

Tiers:

- **Good**: hardened runc container per session (cap-drop ALL, no-new-privileges, deny-by-default seccomp, read-only rootfs + tmpfs, pids/mem/cpu limits, internal network + proxy). Mitigates opportunistic escapes only.
- **Better (target)**: everything above plus `runtime: runsc`. This is the sweet spot for a KVM-less single host and migrates cleanly to k8s later (gVisor is a standard RuntimeClass, GKE Sandbox).
- **Best (later)**: Kata Containers (Cloud Hypervisor) as containerd RuntimeClass, or microsandbox (libkrun, Apache-2.0, Python SDK, OCI images, <200 ms boot, built-in MCP), once we control metal or confirm nested virt. Architect the sandbox service so the runtime is a swappable detail and this upgrade is a config change.

**Action item**: `ls -l /dev/kvm` and `egrep -c 'vmx|svm' /proc/cpuinfo` on the app VPS. (Attempted during research, SSH was blocked from the sandbox running this session.)

## 3. What the industry converges on

Every serious implementation (Anthropic, OpenAI, E2B, OpenHands, ClickHouse/code-interpreter, Cloudflare) lands on the same shape:

1. **A daemon inside the sandbox, a control plane outside.** Nobody execs code into a container from the host. E2B ships `envd`, OpenHands an action-execution FastAPI server, OpenAI a Jupyter kernel manager. The app talks to it over HTTP/gRPC/WS.
2. **Two-plane API**: lifecycle (create/pause/kill, app-authenticated) vs runtime ops (exec, files, stream, per-sandbox token).
3. **Session-scoped sandboxes** created lazily, reaped on idle timeout (5 min–1 h typical). The 2026 evolution is checkpoint/pause instead of kill (Anthropic checkpoints after ~5 min idle, restorable for 30 days). We can start with kill-and-recreate.
4. **Stateful REPL beats stateless execute.** Jupyter kernel protocol is the de-facto in-sandbox standard.
5. **Files move by reference.** Upload → ID → sandbox workdir. Generated files surface as IDs the chat renders. Never mount app storage into the sandbox.
6. **Typed event stream** (token, stdout chunk, tool call, file-created, done) persisted server-side for replay.
7. **Default-deny network with an allowlist egress proxy.** Anthropic's published lessons: every allowed domain is a capability grant, and battle-tested primitives (gVisor, seccomp, hypervisors) held up while custom glue needed repeated fixes.
8. **Resource caps**: ~1 CPU / 2–5 GiB RAM / 5 GiB disk / wall-clock per execution as the standard start.

Most reusable open-source references:

- **ClickHouse/code-interpreter** (Apache-2.0, powers LibreChat): API + worker sandboxes (nsjail or libkrun) + file server + egress gateway, Redis queues, Compose/Helm. Best "hardened execute API" reference.
- **OpenHands runtime + agent-server** (MIT): per-session Docker runtime with an action server inside, event-sourced session replay, `:overlay` copy-on-write mounts (nice for "mount repo, let agent scribble").
- **agent-infra/sandbox (AIO Sandbox)** (Apache-2.0): shell + Jupyter + file API + browser + VSCode in one container with a clean REST API. Fastest prototype path if container-grade isolation is acceptable for a first internal milestone.
- **kubernetes-sigs/agent-sandbox**: the likely future standard on k8s (Sandbox CRD, warm pools, pause/resume, gVisor/Kata via RuntimeClass). Not for today's compose stack, but validates the design.
- Anti-pattern to avoid (documented loudly by Open WebUI): one shared Jupyter kernel/filesystem for all users.

## 4. Proposed architecture in this codebase

### 4.1 Sandbox service (new sibling container)

The repo already has the exact precedent: Snakedispatch is a sibling HTTP service, registered by URL via `SNAKEDISPATCH_BACKENDS`, wrapped by a thin `httpx` client (`services/snakedispatch.py`), resolved through `backend_registry`. Nothing in the stack runs privileged and no Docker socket is mounted anywhere (verified). Keep it that way for the app.

New service `sandbox-service` (working name), a small FastAPI app in its own container:

- Owns sandbox lifecycle. Talks to the Docker daemon through a **filtered socket proxy** (e.g. docker-socket-proxy allowing only container create/start/stop/remove on a dedicated network), so even this service never holds the raw socket.
- API (two planes):
  - `POST /sandboxes` (session id, image, limits) → sandbox id + scoped token
  - `DELETE /sandboxes/{id}`, `GET /sandboxes/{id}` (status, resource usage)
  - `POST /sandboxes/{id}/exec` (code or shell, stream id back)
  - `GET /sandboxes/{id}/stream` (SSE: stdout, stderr, rich MIME, exit)
  - `GET/PUT /sandboxes/{id}/files/{path}` (size-capped, path-validated)
  - `GET /sandboxes/{id}/outputs` (harvest `/outputs`)
- Sandbox containers it creates:
  - `runtime: runsc`, `cap_drop: ALL`, `no-new-privileges`, read-only rootfs + tmpfs `/tmp`, non-root uid, `pids_limit`, `mem_limit`, `cpus`, ulimits, TTL reaper
  - network: attached only to an `internal: true` network with a CONNECT-allowlist proxy sidecar (Squid or similar) as the sole egress. `HTTPS_PROXY` set inside. Allowlist starts at `github.com`, `pypi.org`, `files.pythonhosted.org`, `objects.githubusercontent.com`.
  - image: prebaked uv/conda env (pypsa, pandas, matplotlib, netCDF, an open solver) plus a read-only pypsa-eur reference clone volume, so `git clone --reference` fetches only deltas and cold start is seconds not minutes
  - inside: a Jupyter kernel behind a tiny supervisor (or an OpenHands-style action server). Stateful across turns within a session.
  - storage: docker data-root on xfs with `pquota` so `--storage-opt size=` actually enforces per-container disk
- Warm pool of 2–3 pre-started sandboxes, leased per session, destroyed on release, never reused across users.

App side: `SandboxClient` mirroring `SnakedispatchClient` (same `_proxy_stream` eager-status pattern from `routes/runs.py:230`), a `SANDBOX_BACKENDS`-style setting with a new `"category": "Agent"` in `settings.py`, registry entry, non-fatal startup health check.

Minimal mode (pip install, no Docker): agent chat works with **read-only tools only** (statistics, network queries, report writing). Code execution requires the sandbox service, same way runs require a Snakedispatch backend today. The runs router precedent (`mounted only if settings.resolved_backends`) applies verbatim.

### 4.2 Agent loop and tools

- **PydanticAI v2** as the agent loop (MIT, model-agnostic: Anthropic/OpenAI/Ollama/OpenAI-compatible, typed DI, GA with API-stability commitment). This assumes BYOK across providers is wanted. If we instead commit to Claude-only, the **Claude Agent SDK** buys built-in code-exec/file tooling and session resume, at ~1 GiB RAM per active session (subprocess model) and hard lock-in. Decision needed before the plan.
- Turn execution: `@task_app.task` job in `tasks/jobs.py` queued via `queue_task(...)`, so Celery and in-memory deployments both work and the Tasks tool shows progress for free. One gap to close: there is **no cancel/revoke endpoint** today, and an agent turn needs one.
- Tools (curated, task-shaped, calling services directly, ~8 to start):
  - `list_networks`, `get_network_statistics` (existing statistics service)
  - `get_run`, `get_run_logs` (existing snakedispatch client)
  - `sandbox_exec(code)`, `sandbox_write_file`, `sandbox_read_file`, `clone_workflow(repo_url)` (SandboxClient)
  - `render_chart(echarts_option)` (validated spec, rendered by existing `src/features/charts/`)
  - `save_report(name, content)` (validated as `ReportContent`, the existing block schema does the guardrailing for free)
- Every model response's `usage` lands in a per-call ledger table (user, session, model, in/out/cache tokens). Budget check before each turn. Redis counting semaphore caps concurrent agent sessions per user (Celery `rate_limit` cannot do per-user).

### 4.3 Transport and persistence

- `POST /api/v1/agent/sessions/{id}/messages` creates a turn row and enqueues the task. The worker `XADD`s every typed event (token, tool-call, tool-result, file, usage, error, done) to a **Redis Stream** `agent:{turn_id}` with a ~1 h TTL, then persists final message rows.
- `GET /api/v1/agent/sessions/{id}/stream` is SSE via `StreamingResponse`, replaying from `Last-Event-ID` then tailing. This fixes in passing the known gap in the current run-log SSE (no `Last-Event-ID`, duplicated lines on reconnect) and makes "close the tab, agent keeps working" free.
- Minimal mode: in-process asyncio queue behind the same interface, exactly the `tasks/queue.py` Protocol trick.
- Postgres: `agent_sessions` + `agent_messages(role, parts JSONB, model, status, token columns)` following the `Report` model conventions (UUID PK, owner FK CASCADE, naive-UTC timestamps, `updated_at` concurrency token), Alembic `0010_*`. Artifacts/files as their own rows referenced by ID from message parts, stored under `data_dir/agent/{user_id}/...` with the existing `validate_path` guard.
- Router: `api/routes/agent/` sub-router package (the admin composition pattern), mounted conditionally on `settings.agent_enabled`.

### 4.4 Frontend

- A mocked chat already exists: `src/features/assistant/AssistantPanel.tsx` behind `VITE_ASSISTANT=1`, with slash commands and localStorage history, and a comment saying to swap in a real endpoint. That is the seed.
- Important sequencing constraint: the pending IA plan (`docs/superpowers/plans/2026-08-12-ia-pages-workspace.md`) **deletes the tool registry the assistant currently lives in** and reserves an Assistant slot in the new `WorkspaceShell` inspector panel. Build the real chat against that slot (or as a `TabDescriptor` kind if it should be a full tab), not against `TOOLS`.
- Chat UI: either grow the existing panel, or adopt **assistant-ui** (MIT, shadcn-CLI install, Base UI default flavor, best-in-class tool-call rendering) wired over our typed SSE events via its external-store runtime. Streaming markdown via **Streamdown** (Apache-2.0) rather than raw react-markdown re-parsing per token.
- Rendering: ECharts specs from `render_chart` through existing chart components (interactive, theme-consistent), sandbox matplotlib PNGs as image attachments (the Open WebUI capture-and-inject pattern), reports opened in the existing report workspace tab. Any agent-authored raw HTML renders only in a sandboxed `srcdoc` iframe with no same-origin.
- Reuse: `useEventSource` (`lib/api/sse.ts`), the `runTask` polling rail (`lib/api/tasks.ts`), and the report durability quartet (`use-report.ts`, `draft-stash.ts`, `stores/dirty.ts`, `stores/close-guard.ts`) for agent-authored documents.

## 5. Security invariants (the checklist any implementation must hold)

1. Sandbox runtime is gVisor or stronger. Plain runc is never the boundary.
2. The app container never mounts the Docker socket. Only the sandbox service talks to Docker, through a filtered proxy.
3. Sandbox network is default-deny. All egress goes through an allowlist proxy that logs. Every allowed domain is treated as a capability grant.
4. No app storage, credentials, or API keys are ever mounted or injected into a sandbox. Files move by copy through the service.
5. Sandboxes are per-session, per-user, destroyed after idle timeout, never reused across users.
6. Hard caps always on: cpu, memory, pids, disk quota (xfs pquota), execution wall-clock, session TTL.
7. Everything the sandbox returns (files, images, HTML) is treated as untrusted: size-capped, type-checked, rendered inert (iframe sandbox, no same-origin, CSP).
8. Ownership checks follow the existing `Authorized[T]` / 404-not-403 dependency ladder. Agent tool calls execute with the session owner's permissions, nothing more.
9. Per-user budgets and concurrency caps enforced before each turn, usage ledger persisted.
10. Prompt-injection realism: content read from networks, repos, or the web can steer the agent, so the sandbox blast radius (invariants 3–5) is the actual defense, not model behavior.

## 6. Phased roadmap

- **Phase 0 — verify substrate**: check `/dev/kvm` on the VPS, decide BYOK vs Claude-only, decide chat-as-panel vs chat-as-tab against the IA plan. Land the IA plan first to avoid building on the to-be-deleted tool registry.
- **Phase 1 — chat without sandbox**: agent router + sessions/messages tables + Celery turn task + Redis Stream SSE + read-only tools (statistics, networks, runs) + `save_report` tool + real endpoint behind the existing AssistantPanel. Already useful, zero new attack surface.
- **Phase 2 — sandbox service**: sibling container with gVisor sandboxes, egress proxy, prebaked image, Jupyter-kernel exec, `/outputs` harvesting, `sandbox_exec`/`clone_workflow` tools, warm pool. Gate behind a setting like runs are gated behind backends.
- **Phase 3 — artifacts and reports polish**: file attachments as first-class rows, ECharts generative UI, report iteration UX, cancel/revoke endpoint, budgets UI.
- **Phase 4 — hardening and scale**: pause/checkpoint instead of kill (runsc checkpoint or microVM snapshots), Kata/microsandbox upgrade if KVM available, k8s path via RuntimeClass + agent-sandbox CRDs if the stack ever moves.

## 7. Open questions

1. Is `/dev/kvm` available on the production VPS? (Determines whether the "Best" tier is reachable without new hardware.)
2. BYOK multi-provider or Claude-only? (Picks PydanticAI vs Claude Agent SDK.)
3. Is the agent a workspace inspector panel, a full tab kind, or both? (The IA plan reserves an Assistant slot.)
4. Does minimal (pip) mode need code execution at all, or is read-only chat acceptable there? (Recommendation: read-only, sandbox requires the full stack.)
5. Per-user or per-instance LLM API keys, and where do they live? (Encrypted column vs env, affects settings design.)

## 8. Key sources

Isolation: [gVisor production guide](https://gvisor.dev/docs/user_guide/production/) · [MicroVM state of 2026 survey](https://emirb.github.io/blog/microvm-2026/) · [Anthropic: How we contain Claude](https://www.anthropic.com/engineering/how-we-contain-claude) · [anthropic-experimental/sandbox-runtime](https://github.com/anthropic-experimental/sandbox-runtime) · [microsandbox](https://github.com/microsandbox/microsandbox) · [E2B self-host](https://github.com/e2b-dev/infra/blob/main/self-host.md) · [egress proxy pattern](https://www.innoq.com/en/blog/2026/03/dev-sandbox-network/)

Reference implementations: [ClickHouse/code-interpreter](https://github.com/ClickHouse/code-interpreter) · [OpenHands runtime](https://docs.openhands.dev/openhands/usage/architecture/runtime) · [agent-infra/sandbox](https://github.com/agent-infra/sandbox) · [kubernetes-sigs/agent-sandbox](https://agent-sandbox.sigs.k8s.io/docs/) · [Claude code execution tool](https://platform.claude.com/docs/en/docs/agents-and-tools/tool-use/code-execution-tool) · [OpenAI CI teardown](https://ryan.govost.es/2025/openai-code-interpreter/) · [awesome-sandbox](https://github.com/restyler/awesome-sandbox)

Agent stack: [PydanticAI](https://ai.pydantic.dev/) · [Claude Agent SDK hosting](https://code.claude.com/docs/en/agent-sdk/hosting) · [assistant-ui](https://github.com/assistant-ui/assistant-ui) · [Streamdown](https://github.com/vercel/streamdown) · [resumable chat backend (FastAPI/Celery/Redis)](https://www.zkhan.in/posts/scalable-chat-backend-langgraph/) · [AI SDK message persistence](https://ai-sdk.dev/docs/ai-sdk-ui/chatbot-message-persistence) · [LiteLLM budgets](https://docs.litellm.ai/docs/proxy/users)
