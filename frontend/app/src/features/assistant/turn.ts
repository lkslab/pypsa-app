import type { AgentUsage } from "@/lib/api/agent-stream"
import type { MessagePart } from "@/lib/api/client"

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

/** The plain text of a turn, tool calls and report links left out. */
export function partsText(parts: MessagePart[]): string {
  return parts.map((p) => (p.type === "text" ? p.text : "")).join("")
}
