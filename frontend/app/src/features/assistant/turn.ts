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

/** A persisted message as a TurnView. `error` overrides the generic status text,
 * e.g. with a stream's own wording or a subagent's envelope error. */
export function toTurnView(message: AgentMessageResponse, sessionId: string, error?: string): TurnView {
  const { input_tokens, output_tokens, cache_read_tokens, cache_write_tokens } = message
  return {
    id: message.id,
    sessionId,
    role: message.role,
    parts: message.parts.parts ?? [],
    status: message.status,
    createdAt: message.created_at,
    // The live stream's line while this page saw the turn fail, else the
    // one stored with the message, so a reload keeps the reason.
    error: error ?? message.parts.error ?? undefined,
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
