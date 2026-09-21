/**
 * Shared shape for a child subagent's live state: the envelope a dispatch call
 * resumes with, the child session id a dispatch tool result points at, and one
 * hook mirroring ChatPane's live/persisted handover for the child's own turn.
 * The monitor row, the dispatch chip and the child transcript view all read
 * through this instead of re-deriving it.
 */
import { useEffect, useRef } from "react"
import { type AgentTurnStatus, useAgentTurn } from "@/lib/api/agent-stream"
import type { AgentMessageResponse, MessagePart } from "@/lib/api/client"
import { useAgentMessages } from "@/lib/api/queries"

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
 * A child session's own turn, mirroring ChatPane's live/persisted handover:
 * arms `useAgentTurn` on the newest streaming message and refetches once the
 * stream settles. `onSettled` fires exactly once per settled message id, ref-
 * guarded the same way ChatPane's `finishedRef` is - and once more, ref-
 * guarded per session id, when the hook mounts against a child whose messages
 * are already terminal (a remounted monitor row whose stream this instance
 * never observed), so a caller's awaitingResume still gets poked.
 */
export function useSubagentTurn(sessionId: string | null, onSettled?: () => void): SubagentTurnState {
  const { data: messages, refetch, isError: messagesError } = useAgentMessages(sessionId ?? undefined)
  const streamingMessage = messages?.findLast((m) => m.status === "streaming")
  const liveMessageId = streamingMessage?.id ?? null
  const turn = useAgentTurn(sessionId, liveMessageId)

  const settledRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    if (!liveMessageId) return
    if (turn.status !== "done" && turn.status !== "error" && turn.status !== "cancelled") return
    if (settledRef.current.has(liveMessageId)) return
    settledRef.current.add(liveMessageId)
    void refetch()
    onSettled?.()
  }, [turn.status, liveMessageId, refetch, onSettled])

  // useAgentTurn keeps its last parts around once messageId goes null, so
  // gate on liveMessageId rather than turn.parts alone - otherwise a settled
  // child would keep showing the tool its last turn happened to end on.
  const lastToolCall = turn.parts.findLast((p) => p.type === "tool-call")
  const currentTool =
    liveMessageId && lastToolCall?.type === "tool-call" ? lastToolCall.name : null

  const lastAssistant = messages?.findLast((m) => m.role === "assistant")
  const outputPart = lastAssistant?.parts.parts?.findLast((p) => p.type === "output")
  const envelope = outputPart?.type === "output" ? parseEnvelope(outputPart.envelope) : null

  const anyStreaming = messages?.some((m) => m.status === "streaming") ?? false
  const failed =
    (lastAssistant != null &&
      (lastAssistant.status === "error" ||
        lastAssistant.status === "interrupted" ||
        lastAssistant.status === "cancelled")) ||
    envelope?.error != null
  const phase: SubagentTurnState["phase"] = anyStreaming ? "running" : failed ? "failed" : "finished"

  // Tracks whether this hook instance ever saw a live message, so the
  // mount-terminal effect below only fires for a child it never watched
  // running - a child that did run through to settle here is already
  // covered by the settledRef effect above, and firing both would double-count.
  const everRunningRef = useRef(false)
  useEffect(() => {
    if (liveMessageId) everRunningRef.current = true
  }, [liveMessageId])

  const mountTerminalRef = useRef<Set<string>>(new Set())
  useEffect(() => {
    if (!sessionId) return
    if (!messages || messages.length === 0) return
    if (phase === "running") return
    if (everRunningRef.current) return
    if (mountTerminalRef.current.has(sessionId)) return
    mountTerminalRef.current.add(sessionId)
    onSettled?.()
  }, [sessionId, messages, phase, onSettled])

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
