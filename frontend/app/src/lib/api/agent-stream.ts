/** Typed SSE stream of one agent turn.
 *
 * The server replays the whole turn buffer on every connect, so accumulated
 * state resets on open. That makes native EventSource reconnects safe.
 */
import { useEffect, useRef, useState } from "react"

export type AgentTurnStatus = "idle" | "streaming" | "done" | "error"

export interface AgentToolCall {
  id: string
  name: string
  summary?: string
}

export interface AgentReportRef {
  report_id: string
  name: string
}

export function useAgentTurn(sessionId: string | null, messageId: string | null) {
  const [text, setText] = useState("")
  const [tools, setTools] = useState<AgentToolCall[]>([])
  const [reports, setReports] = useState<AgentReportRef[]>([])
  const [status, setStatus] = useState<AgentTurnStatus>("idle")
  const [error, setError] = useState<string | null>(null)
  const textRef = useRef("")

  useEffect(() => {
    if (!sessionId || !messageId) {
      setStatus("idle")
      return
    }
    textRef.current = ""
    setText("")
    setTools([])
    setReports([])
    setError(null)
    setStatus("streaming")

    const source = new EventSource(
      `/api/v1/agent/sessions/${sessionId}/events?message=${messageId}`,
      { withCredentials: true },
    )
    let dirty = false
    const flushTimer = setInterval(() => {
      if (!dirty) return
      dirty = false
      setText(textRef.current)
    }, 100)

    source.onopen = () => {
      // Full replay follows, drop anything from the previous connection.
      textRef.current = ""
      setText("")
      setTools([])
      setReports([])
    }
    source.addEventListener("text-delta", (e) => {
      textRef.current += (JSON.parse(e.data) as { delta: string }).delta
      dirty = true
    })
    source.addEventListener("tool-call", (e) => {
      const data = JSON.parse(e.data) as AgentToolCall
      setTools((prev) => [...prev, { id: data.id, name: data.name }])
    })
    source.addEventListener("tool-result", (e) => {
      const data = JSON.parse(e.data) as AgentToolCall
      setTools((prev) => prev.map((t) => (t.id === data.id ? { ...t, summary: data.summary } : t)))
    })
    source.addEventListener("report-created", (e) => {
      setReports((prev) => [...prev, JSON.parse(e.data) as AgentReportRef])
    })
    source.addEventListener("error", (e: MessageEvent) => {
      if (e.data) {
        setError((JSON.parse(e.data) as { message: string }).message)
        setStatus("error")
      }
    })
    source.addEventListener("done", () => {
      setText(textRef.current)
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

  return { text, tools, reports, status, error }
}
