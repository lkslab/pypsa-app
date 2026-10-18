import { useRef } from "react"
import type { AgentTurnStatus, AgentUsage } from "@/lib/api/agent-stream"
import type { AgentMessageResponse, MessagePart } from "@/lib/api/client"

/**
 * The parts the chat can render. Extends the OpenAPI `MessagePart` with the
 * reasoning and tool-approval shapes a future backend must emit.
 */
export type ExtendedPart =
  | MessagePart
  | { type: "reasoning"; content: string }
  | { type: "tool-approval"; tool_call_id: string; tool_name: string; args: Record<string, unknown> }

/** One turn, from either a persisted message or the stream in flight. */
export interface TurnView {
  id: string
  sessionId: string
  role: "user" | "assistant" | "event"
  parts: MessagePart[]
  status: "complete" | "streaming" | "error" | "cancelled" | "interrupted"
  createdAt?: string
  usage?: AgentUsage | null
  error?: string | null
  /** The error is the provider refusing the model settings, so no Retry and a
   * pointer to the settings instead. */
  configError?: boolean
  /** The turn's own thumbs rating, server mode only. Undefined for the live
   * turn until ChatPane reloads it from the list once the turn settles. */
  rating?: 1 | -1 | null
  /** Position among the last reply's completed versions, set only while it has two or more. */
  versionIndex?: number | null
  versionCount?: number | null
}

/** Maps the stream's status values onto the ones a rendered turn uses. */
export function liveStatus(status: AgentTurnStatus): TurnView["status"] {
  if (status === "error") return "error"
  if (status === "cancelled") return "cancelled"
  if (status === "done") return "complete"
  return "streaming"
}

/** The plain text of a turn, tool calls and report links left out. */
export function partsText(parts: MessagePart[]): string {
  return parts.map((p) => (p.type === "text" ? p.text : "")).join("")
}

/** The live stream's own account of why a turn failed, kept past the handover. */
export interface TurnFailure {
  error: string
  configError: boolean
}

/** A queued reply is in flight like a streaming one, and a streaming one the failure overrides is failed. */
function viewStatus(status: AgentMessageResponse["status"], failure?: TurnFailure): TurnView["status"] {
  if (status === "queued") return "streaming"
  return failure && status === "streaming" ? "error" : status
}

/** A persisted message as a TurnView. `failure` overrides the generic status
 * text with the live stream's own wording, and a row the refetch still reads as
 * "streaming" (the server emits the error before it commits the status) as failed. */
export function toTurnView(message: AgentMessageResponse, sessionId: string, failure?: TurnFailure): TurnView {
  const { input_tokens, output_tokens, cache_read_tokens, cache_write_tokens } = message
  return {
    id: message.id,
    sessionId,
    role: message.role,
    parts: message.parts.parts ?? [],
    status: viewStatus(message.status, failure),
    createdAt: message.created_at,
    error: failure?.error,
    configError: failure?.configError,
    rating: message.rating,
    versionIndex: message.version_index,
    versionCount: message.version_count,
    usage:
      input_tokens != null && output_tokens != null
        ? {
            input_tokens,
            output_tokens,
            cache_read_tokens: cache_read_tokens ?? 0,
            cache_write_tokens: cache_write_tokens ?? 0,
          }
        : null,
  }
}

interface TurnViewCacheEntry {
  message: AgentMessageResponse
  failure: TurnFailure | undefined
  view: TurnView
}

/**
 * Builds one `TurnView` per persisted message, keeping the same object across
 * renders unless that message's own data or failure changed. `ChatMessage`
 * is memoized on these views, so a stream flush that only touches the live
 * turn - the caller filters that one out of `messages` - never hands a
 * persisted message a fresh prop and re-renders it. The map is keyed by
 * message id and rebuilt each call, so an id that drops out of `messages`
 * (never happens today, but would if one were ever deleted) drops out here too.
 */
export function useCachedTurnViews(
  messages: AgentMessageResponse[],
  sessionId: string,
  failureFor: (message: AgentMessageResponse, index: number) => TurnFailure | undefined,
): TurnView[] {
  const cacheRef = useRef<Map<string, TurnViewCacheEntry>>(new Map())
  const next = new Map<string, TurnViewCacheEntry>()

  const views = messages.map((message, index) => {
    const failure = failureFor(message, index)
    const cached = cacheRef.current.get(message.id)
    const entry: TurnViewCacheEntry =
      cached && cached.message === message && cached.failure === failure
        ? cached
        : { message, failure, view: toTurnView(message, sessionId, failure) }
    next.set(message.id, entry)
    return entry.view
  })

  cacheRef.current = next
  return views
}
