/** Typed SSE stream of one agent turn.
 *
 * The server replays the whole turn buffer on every connect, so accumulated
 * state resets on open. That makes native EventSource reconnects safe.
 */
import { useEffect, useRef, useState } from "react"
import type {
  ChangeCardPart,
  FigurePart,
  MessagePart,
  ReportRefPart,
  RunRefPart,
  ToolCallPart,
} from "./client"

export type AgentTurnStatus = "idle" | "streaming" | "done" | "error" | "cancelled"

export interface AgentUsage {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
}

// Backend error events can carry raw provider internals (status_code, model_name,
// serialized body dicts). Keep clean short messages, scrub the dumps.
// ponytail: heuristic scrub; the real fix is the backend sending a clean message.
function friendlyError(message: string): string {
  const m = message?.trim()
  if (!m) return "Something went wrong."
  if (/cool(ing)?[\s_-]?down|rate.?limit|\b429\b/i.test(m))
    return "The assistant is temporarily rate-limited. Please try again later."
  if (/status_code|model_name|\bbody\b|[{}]/.test(m))
    return "The assistant ran into an error. Please try again."
  return m
}

export function useAgentTurn(sessionId: string | null, messageId: string | null) {
  const [parts, setParts] = useState<MessagePart[]>([])
  const [status, setStatus] = useState<AgentTurnStatus>("idle")
  const [usage, setUsage] = useState<AgentUsage | null>(null)
  const [error, setError] = useState<string | null>(null)
  // Events land faster than a render is worth, so they fold into a ref and the
  // flush timer publishes a fresh array.
  const partsRef = useRef<MessagePart[]>([])

  useEffect(() => {
    if (!sessionId || !messageId) {
      setStatus("idle")
      return
    }
    partsRef.current = []
    setParts([])
    setUsage(null)
    setError(null)
    setStatus("streaming")

    const source = new EventSource(
      `/api/v1/agent/sessions/${sessionId}/events?message=${messageId}`,
      { withCredentials: true },
    )
    let dirty = false
    const publish = () => {
      dirty = false
      setParts([...partsRef.current])
    }
    const flushTimer = setInterval(() => {
      if (dirty) publish()
    }, 100)

    source.onopen = () => {
      // Full replay follows, drop anything from the previous connection.
      partsRef.current = []
      dirty = false
      setParts([])
      setUsage(null)
      setError(null)
    }
    source.addEventListener("text-delta", (e) => {
      const { delta } = JSON.parse(e.data) as { delta: string }
      const last = partsRef.current.at(-1)
      if (last?.type === "text") {
        partsRef.current = [...partsRef.current.slice(0, -1), { ...last, text: last.text + delta }]
      } else {
        partsRef.current = [...partsRef.current, { type: "text", text: delta }]
      }
      dirty = true
    })
    source.addEventListener("tool-call", (e) => {
      const data = JSON.parse(e.data) as Omit<ToolCallPart, "type" | "summary">
      partsRef.current = [
        ...partsRef.current,
        { type: "tool-call", id: data.id, name: data.name, args: data.args, summary: "" },
      ]
      dirty = true
    })
    source.addEventListener("tool-result", (e) => {
      const data = JSON.parse(e.data) as { id: string; summary: string }
      partsRef.current = partsRef.current.map((part) =>
        part.type === "tool-call" && part.id === data.id ? { ...part, summary: data.summary } : part,
      )
      dirty = true
    })
    source.addEventListener("report-created", (e) => {
      const data = JSON.parse(e.data) as Omit<ReportRefPart, "type">
      partsRef.current = [
        ...partsRef.current,
        { type: "report-ref", report_id: data.report_id, name: data.name },
      ]
      dirty = true
    })
    source.addEventListener("run-created", (e) => {
      const data = JSON.parse(e.data) as Omit<RunRefPart, "type">
      partsRef.current = [
        ...partsRef.current,
        { type: "run-ref", run_id: data.run_id, name: data.name },
      ]
      dirty = true
    })
    source.addEventListener("change-card", (e) => {
      const data = JSON.parse(e.data) as Omit<ChangeCardPart, "type">
      partsRef.current = [
        ...partsRef.current,
        { type: "change-card", files: data.files, from_tree: data.from_tree, to_tree: data.to_tree },
      ]
      dirty = true
    })
    source.addEventListener("figure", (e) => {
      const data = JSON.parse(e.data) as Omit<FigurePart, "type">
      partsRef.current = [...partsRef.current, { type: "figure", ...data }]
      dirty = true
    })
    source.addEventListener("usage", (e) => {
      setUsage(JSON.parse(e.data) as AgentUsage)
    })
    source.addEventListener("error", (e: MessageEvent) => {
      // A transport drop fires the same event type without a payload.
      if (!e.data) return
      const data = JSON.parse(e.data) as { kind?: string; message: string }
      if (data.kind === "cancelled") {
        setStatus("cancelled")
        return
      }
      setError(friendlyError(data.message))
      setStatus("error")
    })
    source.addEventListener("done", () => {
      publish()
      setStatus((s) => (s === "streaming" ? "done" : s))
      source.close()
    })
    source.onerror = () => {
      // Native reconnect handles transient drops, the replay makes it safe.
    }

    return () => {
      clearInterval(flushTimer)
      source.close()
    }
  }, [sessionId, messageId])

  return { parts, status, usage, error }
}
