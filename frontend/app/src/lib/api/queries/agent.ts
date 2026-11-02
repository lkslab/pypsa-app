/**
 * The assistant's sessions and messages.
 */
import {
  CancelledError,
  useMutation,
  useQuery,
  useQueryClient,
  type QueryClient,
  type QueryFunctionContext,
  type UseQueryResult,
} from "@tanstack/react-query"
import { useEffect, useRef } from "react"
import { toast } from "sonner"
import {
  api,
  unwrap,
  unwrapVoid,
  type AgentSessionCreate,
  type AgentSessionSummary,
  type AgentSessionView,
  type SkillName,
  type ProjectListResponse,
  type ProjectResponse,
  type WireFrame,
} from "../client"
import { apply, effectKeys, merge } from "../session-view"
import { keys } from "./keys"
import { projectFilterQ } from "./projects"
import { showApiError } from "./shared"

/** The session list, optionally narrowed by a filter AST (the project facet). */
export function useAgentSessions(filterQ?: string, enabled = true) {
  return useQuery({
    queryKey: keys.agentSessionsList(filterQ),
    queryFn: async () =>
      unwrap(await api.GET("/api/v1/agent/sessions/", { params: { query: { filter_q: filterQ } } })),
    enabled,
    staleTime: 5000,
  })
}

/** How long stream frames coalesce before one cache write, so a streaming reply does not re-render per delta. */
export const FLUSH_MS = 100
/** How long a fatally closed stream waits before a fresh EventSource. */
export const REOPEN_MS = 5000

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
    queryKey: keys.agentSession(sessionId),
    queryFn: async ({ signal }: QueryFunctionContext) =>
      unwrap(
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
): UseQueryResult<AgentSessionView> {
  const qc = useQueryClient()
  // Read inside the stream effect without reopening the stream when the caller's project changes.
  const projectIdRef = useRef(projectId)
  projectIdRef.current = projectId

  const query = useQuery({ ...sessionViewQuery(sessionId), enabled: !!sessionId })

  useEffect(() => {
    if (!sessionId) return
    const options = sessionViewQuery(sessionId)
    const { queryKey } = options
    let disposed = false
    let source: EventSource | null = null
    // Frames held back while an open's snapshot is in flight, and the batch one flush writes.
    let buffer: StampedFrame[] = []
    let batch: StampedFrame[] = []
    let flushTimer: ReturnType<typeof setTimeout> | null = null
    let reopenTimer: ReturnType<typeof setTimeout> | null = null
    // Opens seen and the latest one whose snapshot landed; frames buffer while they differ.
    let opened = 0
    let synced = 0
    // Not cleared on reopen: a reconnect may redeliver a tool result this client already handled.
    const firedToolIds = new Set<string>()

    const deliver = (frames: StampedFrame[]) => {
      if (frames.length === 0) return
      qc.setQueryData<AgentSessionView>(queryKey, (view) =>
        view && frames.reduce((acc, { id, frame }) => apply(acc, frame, id), view),
      )
      for (const { frame } of frames) {
        switch (frame.event) {
          case "tool-result":
            if (firedToolIds.has(frame.id)) break
            firedToolIds.add(frame.id)
            for (const key of effectKeys(frame.touched, {
              sessionId,
              projectId: projectIdRef.current,
              boundReportId: qc.getQueryData<AgentSessionView>(queryKey)?.report_id,
            }))
              void qc.invalidateQueries({ queryKey: key })
            break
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

    const onOpen = (es: EventSource) => {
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
            const frames = buffer
            buffer = []
            deliver(frames)
          },
          () => {
            // Without a snapshot the buffer must not apply, or the view jumps past a gap the stream never replays.
            if (disposed || generation !== opened || source !== es) return
            es.close()
            reopenTimer ??= setTimeout(open, REOPEN_MS)
          },
        )
    }

    const open = () => {
      reopenTimer = null
      const es = new EventSource(`/api/v1/agent/sessions/${sessionId}/stream`, { withCredentials: true })
      source = es
      es.onopen = () => onOpen(es)
      // A drop the browser retries itself needs nothing; a closed source gets a fresh one.
      es.onerror = () => {
        if (es.readyState !== EventSource.CLOSED || disposed) return
        reopenTimer = setTimeout(open, REOPEN_MS)
      }
      for (const name of FRAME_NAMES) {
        es.addEventListener(name, (e: MessageEvent<string>) => {
          let frame: WireFrame
          try {
            frame = JSON.parse(e.data) as WireFrame
          } catch (error) {
            console.error(`Dropped a malformed ${name} frame from the session stream.`, error)
            return
          }
          receive({ id: e.lastEventId, frame })
        })
      }
    }
    open()

    return () => {
      disposed = true
      source?.close()
      if (flushTimer) clearTimeout(flushTimer)
      if (reopenTimer) clearTimeout(reopenTimer)
      buffer = []
      batch = []
    }
  }, [sessionId, qc])

  return query
}

export interface CreateAgentSessionOptions {
  /** Files the new session under a project, scoping what the agent can reach. */
  projectId: string
  /** Where the caller opens the session. The assistant has no page of its own. */
  onCreated: (session: AgentSessionView) => void
}

export function useCreateAgentSession({ projectId, onCreated }: CreateAgentSessionOptions) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (name?: string) =>
      // An omitted name takes the server's default. The generated type marks
      // fields with a default as required, so the partial body needs the cast.
      unwrap(
        await api.POST("/api/v1/agent/sessions/", {
          body: { ...(name ? { name } : {}), project_id: projectId } as AgentSessionCreate,
        }),
      ),
    onSuccess: (session) => {
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
      qc.invalidateQueries({ queryKey: keys.projectContents(projectId) })
      onCreated(session)
      toast.success("Chat started")
    },
    onError: showApiError,
  })
}

/**
 * Create a session imperatively. The new-chat composer only learns the project
 * id once the project exists, so it cannot hand one to the hook above. A model
 * chosen before the first message is passed at create time. A null (the default)
 * is left off, so the session follows a later change of the instance default.
 * A report id, when the composer was started with a report tab focused, binds
 * the session so the assistant's saves land in that document; left off the same
 * way when unset. Errors reach the caller, which decides what to do with a
 * project it cannot fill.
 */
export async function createAgentSession(
  qc: QueryClient,
  projectId: string,
  model?: string | null,
  reportId?: string | null,
): Promise<AgentSessionView> {
  const session = unwrap(
    await api.POST("/api/v1/agent/sessions/", {
      body: {
        project_id: projectId,
        ...(model ? { model } : {}),
        ...(reportId ? { report_id: reportId } : {}),
      } as AgentSessionCreate,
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
    keys.agentSessionsList(projectFilterQ(projectId)),
    (old) => old && [summary, ...old],
  )
  void qc.invalidateQueries({ queryKey: keys.agentSessions() })
  void qc.invalidateQueries({ queryKey: keys.projectContents(projectId) })
  return session
}

/** Partial session patch. `name` takes no null, a rename cannot clear it. */
export interface AgentSessionPatch {
  model?: string | null
  name?: string
}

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
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
      qc.invalidateQueries({ queryKey: keys.projectRoot() })
    },
    onError: showApiError,
  })
}

export function useDeleteAgentSession() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (id: string) =>
      unwrap(
        await api.DELETE("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: id } },
        }),
      ),
    onSuccess: (_data, id) => {
      toast.success("Chat deleted")
      qc.removeQueries({ queryKey: keys.agentSession(id) })
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
      qc.invalidateQueries({ queryKey: keys.projectRoot() })
    },
    onError: showApiError,
  })
}

/** One user message, with the skill invoked alongside it, or null. */
export interface OutgoingMessage {
  content: string
  skill: SkillName | null
}

// The turn mutations below invalidate nothing, since the session stream announces each change.

/** Post one user message to a session; the reply arrives on the session stream. */
export async function sendAgentMessage(sessionId: string, { content, skill }: OutgoingMessage) {
  return unwrap(
    await api.POST("/api/v1/agent/sessions/{session_id}/messages", {
      params: { path: { session_id: sessionId } },
      body: { content, skill },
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
  qc.setQueriesData<AgentSessionSummary[]>({ queryKey: keys.agentSessions() }, (old) =>
    old?.map((s) => (s.id === sessionId ? { ...s, name: sessionTitle } : s)),
  )
}

/**
 * Fold the turn stream's `project` frame into the caches directly, so the project row and
 * lists (the sidebar switcher and the projects page read the latter) update without a refetch.
 */
export function applyProjectName(qc: QueryClient, projectId: string, projectName: string): void {
  if (!projectName || !projectId) return
  qc.setQueryData<ProjectResponse>(keys.project(projectId), (old) =>
    old ? { ...old, name: projectName, name_is_default: false } : old,
  )
  // The ["projects"] prefix also matches workflow-status queries
  // (keys.workflowStatus), so the shape is checked before mapping rows.
  qc.setQueriesData<ProjectListResponse>({ queryKey: keys.projects() }, (old) =>
    old && Array.isArray(old.data)
      ? {
          ...old,
          data: old.data.map((p) => (p.id === projectId ? { ...p, name: projectName, name_is_default: false } : p)),
        }
      : old,
  )
}
