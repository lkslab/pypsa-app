/**
 * The assistant's sessions and messages.
 */
import { useMutation, useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query"
import { toast } from "sonner"
import { queryClient } from "../query-client"
import {
  api,
  unwrap,
  unwrapVoid,
  type AgentSessionCreate,
  type AgentSessionResponse,
  type SkillName,
  type ProjectListResponse,
  type ProjectResponse,
} from "../client"
import { keys } from "./keys"
import { showApiError } from "./shared"

// How old a pending monitor's (fired/expired, undelivered) `settled_at` must
// be before the poll backs off from 2s to 10s - the tick loop resumes most
// turns well inside a minute, so a fresher poll matters most early.
const PENDING_BACKOFF_MS = 60_000

/**
 * How often to re-read one session's own detail while nothing is streaming:
 * every 2s with an armed or freshly-pending monitor and no live turn, 10s once
 * any pending monitor has sat undelivered for over a minute, and no polling
 * at all once a live turn is attached or the monitor list is empty - an idle
 * chat makes no requests of its own.
 */
function sessionRefetchInterval(session: AgentSessionResponse | undefined): number | false {
  const monitors = session?.monitors ?? []
  if (!session || session.live_message_id || monitors.length === 0) return false
  const anyStale = monitors.some(
    (m) => m.settled_at != null && Date.now() - Date.parse(m.settled_at) > PENDING_BACKOFF_MS,
  )
  return anyStale ? 10_000 : 2000
}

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

/**
 * One session's own detail: monitors, the live turn's message id, and the
 * child-transcript view's source. Polls itself while a monitor is armed or
 * pending and no turn is streaming - see `sessionRefetchInterval` - so a run,
 * task or subagent settling surfaces without any caller of its own driving a
 * poll loop.
 */
export function useAgentSession(sessionId: string | undefined) {
  return useQuery({
    queryKey: keys.agentSession(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/{session_id}", {
          params: { path: { session_id: sessionId! } },
        }),
      ),
    enabled: !!sessionId,
    staleTime: 5000,
    refetchInterval: (query) => sessionRefetchInterval(query.state.data),
  })
}

export function useAgentMessages(sessionId: string | undefined) {
  return useQuery({
    queryKey: keys.agentMessages(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/v1/agent/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId! } },
        }),
      ),
    enabled: !!sessionId,
    staleTime: 5000,
  })
}

export interface CreateAgentSessionOptions {
  /** Files the new session under a project, scoping what the agent can reach. */
  projectId: string
  /** Where the caller opens the session. The assistant has no page of its own. */
  onCreated: (session: AgentSessionResponse) => void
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
  projectId: string,
  model?: string | null,
  reportId?: string | null,
): Promise<AgentSessionResponse> {
  const session = unwrap(
    await api.POST("/api/v1/agent/sessions/", {
      body: {
        project_id: projectId,
        ...(model ? { model } : {}),
        ...(reportId ? { report_id: reportId } : {}),
      } as AgentSessionCreate,
    }),
  )
  void queryClient.invalidateQueries({ queryKey: keys.agentSessions() })
  void queryClient.invalidateQueries({ queryKey: keys.projectContents(projectId) })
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
      qc.removeQueries({ queryKey: keys.agentMessages(id) })
      qc.invalidateQueries({ queryKey: keys.agentSessions() })
      qc.invalidateQueries({ queryKey: keys.projectRoot() })
    },
    onError: showApiError,
  })
}

/** One user message, with the skill the user invoked alongside it (null for none). */
export interface OutgoingMessage {
  content: string
  skill: SkillName | null
}

export function useSendAgentMessage(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ content, skill }: OutgoingMessage) =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId } },
          body: { content, skill },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
      // The send may have loaded the skill into the session.
      qc.invalidateQueries({ queryKey: keys.agentSession(sessionId) })
    },
    onError: showApiError,
  })
}

export function useRegenerateMessage(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async (messageId: string) =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/messages/{message_id}/regenerate", {
          params: { path: { session_id: sessionId, message_id: messageId } },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
    },
    onError: showApiError,
  })
}

export function useSetActiveVersion(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async ({ messageId, index }: { messageId: string; index: number }) =>
      unwrapVoid(
        await api.PUT("/api/v1/agent/sessions/{session_id}/messages/{message_id}/active-version", {
          params: { path: { session_id: sessionId, message_id: messageId } },
          body: { index },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
      qc.invalidateQueries({ queryKey: keys.agentSession(sessionId) })
    },
    onError: showApiError,
  })
}

export function useCancelAgentSession(sessionId: string) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: async () =>
      unwrap(
        await api.POST("/api/v1/agent/sessions/{session_id}/cancel", {
          params: { path: { session_id: sessionId } },
        }),
      ),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
    },
    onError: showApiError,
  })
}

export interface GeneratedTitles {
  sessionId: string
  sessionTitle: string | null
  projectName: string | null
  projectId: string | null
}

/**
 * Fold the turn stream's `title` event into the caches directly. The event
 * carries the applied values, so the session lists/detail and the project
 * row/lists (the sidebar switcher and the projects page read the latter)
 * update without a refetch.
 */
export function applyGeneratedTitles(qc: QueryClient, titles: GeneratedTitles): void {
  const { sessionId, sessionTitle, projectName, projectId } = titles
  if (sessionTitle) {
    // One prefix covers the filtered lists and the nested per-session detail.
    qc.setQueriesData<AgentSessionResponse[] | AgentSessionResponse>(
      { queryKey: keys.agentSessions() },
      (old) => {
        if (!old) return old
        if (Array.isArray(old)) {
          return old.map((s) => (s.id === sessionId ? { ...s, name: sessionTitle } : s))
        }
        return old.id === sessionId ? { ...old, name: sessionTitle } : old
      },
    )
  }
  if (projectName && projectId) {
    qc.setQueryData<ProjectResponse>(keys.project(projectId), (old) =>
      old ? { ...old, name: projectName, name_is_default: false } : old,
    )
    // The ["projects"] prefix also matches workflow-status queries
    // (keys.workflowStatus), so the shape is checked before mapping rows.
    qc.setQueriesData<ProjectListResponse>({ queryKey: keys.projects() }, (old) =>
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
}
