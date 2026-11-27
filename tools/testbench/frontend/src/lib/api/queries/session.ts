/**
 * The Session page's reads, the session row itself, its turns, one turn's
 * span tree, one span's detail, its reconstructed prompt (plus a diff against
 * another turn's), the chat messages, the artifacts/referee view, and the
 * runs/figures a turn produced. Each hook mirrors the shape of
 * `queries/sessions.ts` - a thin `useQuery` over `api` and `unwrap`, keyed
 * from `keys.ts`.
 */
import { useQuery } from "@tanstack/react-query"
import { api, unwrap } from "@/lib/api/client"
import { keys } from "./keys"

export interface TextPart {
  type: "text"
  text: string
}

export interface ToolCallPart {
  type: "tool-call"
  id: string
  name: string
  args: Record<string, unknown>
  summary: string
}

export interface RunRefPart {
  type: "run-ref"
  run_id: string
  name: string
}

export interface ChangedFileEntry {
  path: string
  status: string
  additions: number | null
  deletions: number | null
}

export interface ChangeCardPart {
  type: "change-card"
  files: ChangedFileEntry[]
  from_tree: string
  to_tree: string
}

export interface FigurePart {
  type: "figure"
  figure_id: string
  name: string
  caption: string
  media_type: string
  interactive_id: string
}

/** The app's `MessagePart` discriminated union (`schemas/agent.py`), which the
 * console only ever consumes through the untyped `/messages` passthrough. */
export type MessagePart =
  | TextPart
  | ToolCallPart
  | RunRefPart
  | ChangeCardPart
  | FigurePart
  | CustomFigurePart

/** A project figure bundle a turn drew (an app-rendered chart); the console
 * names it and links into the app, which draws it. */
export interface CustomFigurePart {
  type: "custom-figure"
  figure_id: string
  project_id: string
  title: string
  directive: string
}

export type MessageRole = "user" | "assistant" | "event"
export type MessageStatus = "complete" | "streaming" | "error" | "cancelled" | "interrupted"

/** One chat row, folded from the app's `AgentMessageResponse` shape. */
export interface AgentMessage {
  id: string
  role: MessageRole
  status: MessageStatus
  parts: MessagePart[]
  created_at: string
}

function asMessage(row: Record<string, unknown>): AgentMessage {
  const envelope = row.parts as { parts?: MessagePart[] } | undefined
  return {
    id: String(row.id),
    role: row.role as MessageRole,
    status: row.status as MessageStatus,
    parts: envelope?.parts ?? [],
    created_at: String(row.created_at),
  }
}

export function useSession(sessionId: string) {
  return useQuery({
    queryKey: keys.session(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}", { params: { path: { session_id: sessionId } } }),
      ),
  })
}

export function useTurns(sessionId: string) {
  return useQuery({
    queryKey: keys.turns(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/turns", {
          params: { path: { session_id: sessionId } },
        }),
      ),
  })
}

/** A turn's span tree, disabled until a `messageId` is selected. */
export function useSpans(sessionId: string, messageId: string | undefined) {
  return useQuery({
    queryKey: keys.spans(sessionId, messageId ?? ""),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/turns/{message_id}/spans", {
          params: { path: { session_id: sessionId, message_id: messageId ?? "" } },
        }),
      ),
    enabled: messageId !== undefined,
  })
}

/** One span's full detail, disabled until a `spanId` is selected. */
export function useSpanDetail(spanId: string | undefined) {
  return useQuery({
    queryKey: keys.span(spanId ?? ""),
    queryFn: async () =>
      unwrap(await api.GET("/api/spans/{span_id}", { params: { path: { span_id: spanId ?? "" } } })),
    enabled: spanId !== undefined,
  })
}

/** The session's three named artifacts plus the three referee stage checks. */
export function useArtifacts(sessionId: string) {
  return useQuery({
    queryKey: keys.artifacts(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/artifacts", {
          params: { path: { session_id: sessionId } },
        }),
      ),
  })
}

/** A turn's reconstructed first model request, disabled until a `messageId` is selected. */
export function usePrompt(sessionId: string, messageId: string | undefined) {
  return useQuery({
    queryKey: keys.prompt(sessionId, messageId ?? ""),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/turns/{message_id}/prompt", {
          params: { path: { session_id: sessionId, message_id: messageId ?? "" } },
        }),
      ),
    enabled: messageId !== undefined,
  })
}

/** The unified diff between the two `"{sessionId}/{messageId}"` refs `a` and
 * `b`, disabled until both are picked. */
export function usePromptDiff(a: string | undefined, b: string | undefined) {
  return useQuery({
    queryKey: keys.promptDiff(a ?? "", b ?? ""),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/prompt-diff", {
          params: { query: { a: a ?? "", b: b ?? "" } },
        }),
      ),
    enabled: a !== undefined && b !== undefined,
  })
}

/** The session's chat messages, folded from the app's raw passthrough rows. */
export function useMessages(sessionId: string) {
  return useQuery({
    queryKey: keys.messages(sessionId),
    queryFn: async () => {
      const rows = unwrap(
        await api.GET("/api/sessions/{session_id}/messages", {
          params: { path: { session_id: sessionId } },
        }),
      )
      return rows.map(asMessage)
    },
  })
}

/** Every run a turn kicked off, as referenced from its message parts. */
export function useRuns(sessionId: string) {
  return useQuery({
    queryKey: keys.runs(sessionId),
    queryFn: async () =>
      unwrap(await api.GET("/api/sessions/{session_id}/runs", { params: { path: { session_id: sessionId } } })),
  })
}

/** Every figure a turn stored, as referenced from its message parts. */
export function useFigures(sessionId: string) {
  return useQuery({
    queryKey: keys.figures(sessionId),
    queryFn: async () =>
      unwrap(
        await api.GET("/api/sessions/{session_id}/figures", {
          params: { path: { session_id: sessionId } },
        }),
      ),
  })
}
