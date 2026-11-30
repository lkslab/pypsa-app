/**
 * The assistant's sessions and messages.
 */
import {
  CancelledError,
  queryOptions,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryFunctionContext,
  type UseQueryResult,
} from "@tanstack/react-query"
import { useEffect, useRef } from "react"
import { toast } from "sonner"
import { api, unwrap, unwrapSchema, unwrapVoid } from "../client"
import type {
  AgentSessionCreate,
  MessageContext,
  AgentSessionSummary,
  AgentSessionView,
  ChartRefPart,
  ProjectListResponse,
  ProjectResponse,
  QuestionAnswer,
  Resource,
  WireFrame,
} from "../types"
import type { paths } from "../schema"
import { apply, merge } from "../session-view"
import { openStream } from "../stream"
import { adminKeys } from "./admin"
import { boardKeys } from "./boards"
import { networkKeys } from "./networks"
import { projectFilterQ, projectKeys } from "./projects"
import { reportKeys } from "./reports"
import { runKeys } from "./runs"
import { gated, showApiError, type ReadOptions } from "./shared"

export const agentKeys = {
  sessions: () => ["agent-sessions"],
  sessionList: (filterQ: string | undefined) => ["agent-sessions", filterQ ?? null],
  // Off the list prefix: the session's stream keeps the view current, so a list
  // invalidation never refetches it.
  session: (id: string | undefined) => ["agent-session", id],
  topics: (projectId: string | undefined) => ["agent-topics", projectId ?? null],
  // The open study's read, refreshed by the `study` touch rather than the stream's snapshot.
  study: (id: string | undefined) => ["agent-session-study", id],
}

export interface ToolEffectContext {
  sessionId: string
  projectId?: string
}

export type QueryKeys = readonly (readonly unknown[])[]

/** The query keys each touched resource stales, given the turn's session and project. */
const resourceKeys = {
  runs: () => [runKeys.lists(), adminKeys.runs()],
  session: (ctx) => [agentKeys.session(ctx.sessionId)],
  "project-contents": (ctx) => (ctx.projectId ? [projectKeys.contents(ctx.projectId)] : []),
  workflow: (ctx) => (ctx.projectId ? [projectKeys.detail(ctx.projectId)] : []),
  workdir: (ctx) => (ctx.projectId ? [projectKeys.workdirRoot(ctx.projectId)] : []),
  networks: (ctx) => (ctx.projectId ? [networkKeys.list(ctx.projectId)] : []),
  reports: () => [reportKeys.lists()],
  study: (ctx) => [agentKeys.study(ctx.sessionId)],
  boards: (ctx) => (ctx.projectId ? [boardKeys.all(ctx.projectId)] : []),
} satisfies Record<Resource, (ctx: ToolEffectContext) => QueryKeys>

/** The union of each touched resource's keys, deduplicated by key identity. */
export function effectKeys(touched: readonly Resource[], ctx: ToolEffectContext): QueryKeys {
  const seen = new Set<string>()
  const out: (readonly unknown[])[] = []
  for (const resource of touched) {
    for (const key of resourceKeys[resource](ctx)) {
      const id = JSON.stringify(key)
      if (seen.has(id)) continue
      seen.add(id)
      out.push(key)
    }
  }
  return out
}

/** The session's open study with its bundle review. Gated off until the study skill is loaded. */
export function useSessionStudy(sessionId: string | undefined, enabled: boolean) {
  return useQuery({
    queryKey: agentKeys.study(sessionId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/{session_id}/study", {
          params: { path: { session_id: sessionId! } },
          signal,
        }),
      ),
    enabled: enabled && !!sessionId,
    // A missing read leaves the card absent rather than failing the chat pane.
    throwOnError: false,
  })
}

/** The session list, optionally narrowed by a filter AST (the project facet). */
export const agentSessionsQuery = (filterQ?: string) =>
  queryOptions({
    queryKey: agentKeys.sessionList(filterQ),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/", {
          signal,
          params: { query: { filter_q: filterQ } },
        }),
      ),
    staleTime: 5000,
  })

export function useAgentSessions(filterQ?: string, opts?: ReadOptions) {
  const query = agentSessionsQuery(filterQ)
  return useQuery({ ...query, ...gated(query, opts) })
}

/** The study topics offered on the new-chat hero. Empty when the model has no topic cards. */
export function useAgentTopics(projectId?: string) {
  return useQuery({
    queryKey: agentKeys.topics(projectId),
    queryFn: async ({ signal }) =>
      unwrap(
        await api.GET("/api/v1/agent/topics", {
          signal,
          params: { query: { project_id: projectId } },
        }),
      ),
    staleTime: 60_000,
  })
}

/** How long stream frames coalesce before one cache write, so a streaming reply does not re-render per delta. */
export const FLUSH_MS = 100

const FRAME_NAMES = [
  "message",
  "text-delta",
  "part",
  "tool-result",
  "session",
  "project",
  "monitors",
] as const satisfies readonly WireFrame["event"][]

/** A frame with the log id the wire stamped it with (`MessageEvent.lastEventId`). */
interface StampedFrame {
  id: string
  frame: WireFrame
}

/** The view query's options, which the open's fetch must reuse or `fetchQuery` drops `merge`. */
function sessionViewQuery(sessionId: string | undefined) {
  return {
    queryKey: agentKeys.session(sessionId),
    queryFn: async ({ signal }: QueryFunctionContext) =>
      unwrapSchema<AgentSessionView>(
        await api.GET("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: sessionId! } },
          signal,
        }),
      ),
    // TanStack types the sharing callback over `unknown`; this query only ever holds a view.
    structuralSharing: (old: unknown, fresh: unknown) =>
      merge(old as AgentSessionView | undefined, fresh as AgentSessionView),
  }
}

/**
 * One session's view, kept current by its stream. Each open buffers frames, fetches a snapshot
 * taken after the log head, then applies the buffer over it. Outside an open, frames coalesce
 * into one write per `FLUSH_MS`.
 */
export function useSessionView(
  sessionId: string | undefined,
  projectId?: string,
  opts?: { onChartRef?(part: ChartRefPart): void },
): UseQueryResult<AgentSessionView> {
  const qc = useQueryClient()
  // Held in a ref like the project, so a new callback never reopens the stream.
  const onChartRefRef = useRef(opts?.onChartRef)
  onChartRefRef.current = opts?.onChartRef
  // Read inside the stream effect without reopening the stream when the caller's project changes.
  const projectIdRef = useRef(projectId)
  projectIdRef.current = projectId

  const query = useQuery({ ...sessionViewQuery(sessionId), enabled: !!sessionId })

  useEffect(() => {
    if (!sessionId) return
    const options = sessionViewQuery(sessionId)
    const { queryKey } = options
    let disposed = false
    // Frames held back while an open's snapshot is in flight, and the batch one flush writes.
    let buffer: StampedFrame[] = []
    let batch: StampedFrame[] = []
    let flushTimer: ReturnType<typeof setTimeout> | null = null
    // Opens seen and the latest one whose snapshot landed; frames buffer while they differ.
    let opened = 0
    let synced = 0
    // Not cleared on reopen: a reconnect may redeliver a tool result this client already handled.
    const firedToolIds = new Set<string>()
    const firedChartRefs = new Set<string>()
    const firedReportRefs = new Set<string>()

    const deliver = (frames: StampedFrame[]) => {
      if (frames.length === 0) return
      qc.setQueryData<AgentSessionView>(
        queryKey,
        (view) => view && frames.reduce((acc, { id, frame }) => apply(acc, frame, id), view),
      )
      for (const { frame } of frames) {
        switch (frame.event) {
          case "tool-result":
            if (firedToolIds.has(frame.id)) break
            firedToolIds.add(frame.id)
            for (const key of effectKeys(frame.touched, {
              sessionId,
              projectId: projectIdRef.current,
            }))
              void qc.invalidateQueries({ queryKey: key })
            break
          case "part": {
            const { part } = frame
            const key = `${frame.message_id}:${frame.index}`
            if (part.type === "report-ref") {
              if (firedReportRefs.has(key)) break
              firedReportRefs.add(key)
              void qc.invalidateQueries({ queryKey: reportKeys.detail(part.report_id) })
              break
            }
            if (part.type !== "chart-ref" || part.project_id !== projectIdRef.current) break
            if (firedChartRefs.has(key)) break
            firedChartRefs.add(key)
            onChartRefRef.current?.(part)
            break
          }
          case "session":
            applySessionTitle(qc, sessionId, frame.name)
            break
          case "project":
            applyProjectName(qc, frame.project_id, frame.name)
            break
        }
      }
    }

    const flush = () => {
      if (flushTimer) clearTimeout(flushTimer)
      flushTimer = null
      const frames = batch
      batch = []
      deliver(frames)
    }

    const receive = (stamped: StampedFrame) => {
      if (synced < opened) {
        buffer.push(stamped)
        return
      }
      batch.push(stamped)
      flushTimer ??= setTimeout(flush, FLUSH_MS)
    }

    // The open's snapshot; a cancelled fetch is retried and dedupes onto its replacement.
    const snapshot = (generation: number): Promise<unknown> =>
      qc.fetchQuery(options).catch((error: unknown) => {
        if (!(error instanceof CancelledError) || disposed || generation !== opened) throw error
        return snapshot(generation)
      })

    const onOpen = () => {
      // Frames from before a reconnect do not wait on its snapshot.
      flush()
      const generation = ++opened
      void qc
        .cancelQueries({ queryKey, exact: true })
        .then(() => snapshot(generation))
        .then(
          () => {
            // A later open supersedes this one and applies the buffer after its own snapshot.
            if (disposed || generation !== opened) return
            synced = generation
            handle.markSynced()
            const frames = buffer
            buffer = []
            deliver(frames)
          },
          () => {
            // Without a snapshot the buffer must not apply, or the view jumps past a gap the stream never replays.
            if (disposed || generation !== opened) return
            handle.reconnect()
          },
        )
    }

    const onEvent = (name: string, data: string, id: string) => {
      let frame: WireFrame
      try {
        frame = JSON.parse(data) as WireFrame
      } catch (error) {
        console.error(`Dropped a malformed ${name} frame from the session stream.`, error)
        return
      }
      receive({ id, frame })
    }

    const handle = openStream(`/api/v1/agent/sessions/${sessionId}/stream`, {
      events: FRAME_NAMES,
      onOpen,
      onEvent,
    })

    return () => {
      disposed = true
      handle?.close()
      if (flushTimer) clearTimeout(flushTimer)
      buffer = []
      batch = []
    }
  }, [sessionId, qc])

  return query
}

/**
 * Create a session imperatively. The new-chat composer only learns the project
 * id once the project exists, so it cannot hand one to the hook above. A model
 * chosen before the first message is passed at create time. A null (the default)
 * is left off, so the session follows a later change of the instance default.
 * Errors reach the caller, which decides what to do with a
 * project it cannot fill.
 */
export async function createAgentSession(
  qc: QueryClient,
  projectId: string,
  model?: string | null,
  topic?: string | null,
): Promise<AgentSessionView> {
  const session = unwrapSchema<AgentSessionView>(
    await api.POST("/api/v1/agent/sessions/", {
      body: {
        project_id: projectId,
        ...(model ? { model } : {}),
        ...(topic ? { topic } : {}),
      } as AgentSessionCreate, // `name` is required only by the generator; the server defaults it
    }),
  )
  const summary: AgentSessionSummary = {
    id: session.id,
    name: session.name,
    model: session.model,
    project_id: session.project_id,
    updated_at: session.updated_at,
  }
  qc.setQueryData<AgentSessionSummary[]>(
    agentKeys.sessionList(projectFilterQ(projectId)),
    (old) => old && [summary, ...old],
  )
  void qc.invalidateQueries({ queryKey: agentKeys.sessions() })
  void qc.invalidateQueries({ queryKey: projectKeys.contents(projectId) })
  return session
}

/** Partial session patch. `name` takes no null, a rename cannot clear it. */
export type AgentSessionPatch = NonNullable<
  paths["/api/v1/agent/sessions/{session_id}"]["patch"]["requestBody"]
>["content"]["application/json"]

export function useUpdateAgentSession(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (patch: AgentSessionPatch) =>
      unwrap(
        await api.PATCH("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: sessionId } },
          body: patch,
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
      qc.invalidateQueries({ queryKey: projectKeys.root() })
    },
    onError: showApiError,
  })
}

export function useDeleteAgentSession() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrapVoid(
        await api.DELETE("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: id } },
        }),
      ),
    onSuccess: (_data, id) => {
      toast.success("Chat deleted")
      qc.removeQueries({ queryKey: agentKeys.session(id) })
      qc.invalidateQueries({ queryKey: agentKeys.sessions() })
      qc.invalidateQueries({ queryKey: projectKeys.root() })
    },
    onError: showApiError,
  })
}

/** One user message with its view context. */
export interface OutgoingMessage {
  content: string
  context: MessageContext
  /** The user's picks on the open question batch; sent only when present. */
  answers?: QuestionAnswer[]
}

// The turn mutations below invalidate nothing, since the session stream announces each change.

/** Post one user message to a session; the reply arrives on the session stream. */
export async function sendAgentMessage(
  sessionId: string,
  { content, context, answers }: OutgoingMessage,
) {
  return unwrap(
    await api.POST("/api/v1/agent/sessions/{session_id}/messages", {
      params: { path: { session_id: sessionId } },
      body: { content, context, ...(answers && { answers }) },
    }),
  )
}

export function useSendAgentMessage(sessionId: string) {
  return useMutation({
    mutationFn: (message: OutgoingMessage) => sendAgentMessage(sessionId, message),
    onError: showApiError,
  })
}

export function useRegenerateMessage(sessionId: string) {
  return useMutation({
    mutationFn: async (messageId: string) =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/messages/{message_id}/regenerate", {
          params: { path: { session_id: sessionId, message_id: messageId } },
        }),
      ),
    onError: showApiError,
  })
}

export function useSetActiveVersion(sessionId: string) {
  return useMutation({
    mutationFn: async ({ messageId, index }: { messageId: string; index: number }) =>
      unwrapVoid(
        await api.PUT("/api/v1/agent/sessions/{session_id}/messages/{message_id}/active-version", {
          params: { path: { session_id: sessionId, message_id: messageId } },
          body: { index },
        }),
      ),
    onError: showApiError,
  })
}

export function useCancelAgentSession(sessionId: string) {
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/cancel", {
          params: { path: { session_id: sessionId } },
        }),
      ),
    onError: showApiError,
  })
}

/**
 * Fold the stream's `session` frame into the session lists without a refetch.
 */
export function applySessionTitle(qc: QueryClient, sessionId: string, sessionTitle: string): void {
  if (!sessionTitle) return
  qc.setQueriesData<AgentSessionSummary[]>({ queryKey: agentKeys.sessions() }, (old) =>
    old?.map((s) => (s.id === sessionId ? { ...s, name: sessionTitle } : s)),
  )
}

/**
 * Fold the turn stream's `project` frame into the caches directly, so the project row and
 * lists (the sidebar switcher and the projects page read the latter) update without a refetch.
 */
export function applyProjectName(qc: QueryClient, projectId: string, projectName: string): void {
  if (!projectName || !projectId) return
  qc.setQueryData<ProjectResponse>(projectKeys.detail(projectId), (old) =>
    old ? { ...old, name: projectName, name_is_default: false } : old,
  )
  // The ["projects"] prefix matches every cached list, so the shape is checked before mapping rows.
  qc.setQueriesData<ProjectListResponse>({ queryKey: projectKeys.lists() }, (old) =>
    old && Array.isArray(old.data)
      ? {
          ...old,
          data: old.data.map((p) =>
            p.id === projectId ? { ...p, name: projectName, name_is_default: false } : p,
          ),
        }
      : old,
  )
}
