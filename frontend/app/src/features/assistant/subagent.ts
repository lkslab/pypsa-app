/**
 * Shared shape for a child subagent's live state: the envelope a dispatch call
 * resumes with, the child session id a dispatch tool result points at, and one
 * hook mirroring ChatPane's live/persisted handover for the child's own turn.
 * The monitor row, the dispatch chip and the child transcript view all read
 * through this instead of re-deriving it.
 */
import { useQueryClient } from "@tanstack/react-query"
import { useEffect } from "react"
import { type AgentTurnStatus, useAgentTurn } from "@/lib/api/agent-stream"
import type { AgentMessageResponse, MessagePart } from "@/lib/api/client"
import { keys, useAgentMessages, useAgentSession } from "@/lib/api/queries"
import type { ToolEffectContext } from "@/lib/api/tool-effects"

/** Phase 1's SubagentEnvelope shape, replayed on the subagent-ref and output parts. */
export interface SubagentEnvelope {
  output: string | Record<string, unknown> | null
  error: string | null
  requests: number
  input_tokens: number
  output_tokens: number
}

/** Tolerant of a missing or mistyped key: every field falls back to null/0. */
export function parseEnvelope(raw: Record<string, unknown>): SubagentEnvelope {
  const { output, error, requests, input_tokens, output_tokens } = raw
  return {
    output:
      typeof output === "string" || (typeof output === "object" && output !== null)
        ? (output as string | Record<string, unknown>)
        : null,
    error: typeof error === "string" ? error : null,
    requests: typeof requests === "number" ? requests : 0,
    input_tokens: typeof input_tokens === "number" ? input_tokens : 0,
    output_tokens: typeof output_tokens === "number" ? output_tokens : 0,
  }
}

/**
 * The child session id a dispatch tool's result summary points at. The
 * summary is free text for every other tool, so prose and JSON missing the
 * dispatched marker both read as no target rather than throwing.
 */
export function dispatchTarget(summary: string): string | null {
  try {
    const parsed = JSON.parse(summary) as unknown
    if (typeof parsed !== "object" || parsed === null) return null
    const { status, session_id } = parsed as Record<string, unknown>
    return status === "dispatched" && typeof session_id === "string" ? session_id : null
  } catch {
    return null
  }
}

/** A field value as the right side of a `key: value` line: strings render bare,
 * everything else as JSON. Values always come from a JSON-decoded envelope or
 * tool input, so stringify can neither throw nor return undefined. */
export function formatFieldValue(value: unknown): string {
  return typeof value === "string" ? value : JSON.stringify(value)
}

export interface SubagentTurnState {
  messages: AgentMessageResponse[] | undefined
  /** The child's messages query failed - the view has no transcript to show. */
  messagesError: boolean
  liveMessageId: string | null
  liveParts: MessagePart[]
  /** The armed turn's own stream status, for the live message's status/error passthrough. */
  status: AgentTurnStatus
  error: string | null
  currentTool: string | null
  phase: "running" | "finished" | "failed"
  envelope: SubagentEnvelope | null
}

/**
 * A child session's own turn, mirroring ChatPane's live/persisted handover.
 * Its live turn is discovered the same way ChatPane's is: the child session's
 * own `live_message_id`, never a scan of its messages. `ctx`, when given,
 * lets the child's own tool calls refresh the same views a top-level turn's
 * would (passed straight through to `useAgentTurn`).
 */
export function useSubagentTurn(sessionId: string | null, ctx?: ToolEffectContext): SubagentTurnState {
  const qc = useQueryClient()
  const { data: messages, isError: messagesError } = useAgentMessages(sessionId ?? undefined)
  const { data: session } = useAgentSession(sessionId ?? undefined)
  const liveMessageId = session?.live_message_id ?? null
  const turn = useAgentTurn(sessionId, liveMessageId, ctx)

  // The stream itself observes the child's own turn ending live, so no poll
  // is needed here - just refresh its messages (the transcript handover) and
  // its own session detail (clearing live_message_id) once it settles.
  useEffect(() => {
    if (!sessionId || !liveMessageId) return
    if (turn.status !== "done" && turn.status !== "error" && turn.status !== "cancelled") return
    qc.invalidateQueries({ queryKey: keys.agentMessages(sessionId) })
    qc.invalidateQueries({ queryKey: keys.agentSession(sessionId) })
  }, [turn.status, liveMessageId, sessionId, qc])

  // useAgentTurn keeps its last parts around once messageId goes null, so
  // gate on liveMessageId rather than turn.parts alone - otherwise a settled
  // child would keep showing the tool its last turn happened to end on.
  const lastToolCall = turn.parts.findLast((p) => p.type === "tool-call")
  const currentTool =
    liveMessageId && lastToolCall?.type === "tool-call" ? lastToolCall.name : null

  const lastAssistant = messages?.findLast((m) => m.role === "assistant")
  const outputPart = lastAssistant?.parts.parts?.findLast((p) => p.type === "output")
  const envelope = outputPart?.type === "output" ? parseEnvelope(outputPart.envelope) : null

  const anyStreaming = liveMessageId != null || (messages?.some((m) => m.status === "streaming") ?? false)
  const failed =
    (lastAssistant != null &&
      (lastAssistant.status === "error" ||
        lastAssistant.status === "interrupted" ||
        lastAssistant.status === "cancelled")) ||
    envelope?.error != null
  const phase: SubagentTurnState["phase"] = anyStreaming ? "running" : failed ? "failed" : "finished"

  return {
    messages,
    messagesError,
    liveMessageId,
    liveParts: turn.parts,
    status: turn.status,
    error: turn.error,
    currentTool,
    phase,
    envelope,
  }
}
