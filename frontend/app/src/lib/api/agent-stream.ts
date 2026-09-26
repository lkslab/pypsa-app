/** Typed SSE stream of one agent turn.
 *
 * The server replays the whole turn buffer on every connect, so accumulated
 * state resets on open. That makes native EventSource reconnects safe.
 */
import { useEffect, useRef, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import type {
  ChangeCardPart,
  CustomFigurePart,
  FigurePart,
  MessagePart,
  PlotPart,
  ReportRefPart,
  ToolCallPart,
} from "./client"
import { applyGeneratedTitles } from "./queries/agent"
import { keys } from "./queries/keys"
import { queryClient } from "./query-client"

const MAX_RECONNECTS = 5

export type AgentTurnStatus = "idle" | "streaming" | "done" | "error" | "cancelled"

export interface AgentUsage {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
}

// The backend condenses a provider failure into one readable line (the model,
// the status and the provider's own reason), shown as it is. Rate limits get
// a plainer line, and anything still shaped like a raw pydantic-ai dump is
// scrubbed as a fallback.
function friendlyError(message: string): string {
  const m = message?.trim()
  if (!m) return "Something went wrong."
  if (/cool(ing)?[\s_-]?down|rate.?limit|\b429\b/i.test(m))
    return "The assistant is temporarily rate-limited. Please try again later."
  if (/status_code: .*model_name: /.test(m)) return "The assistant ran into an error. Please try again."
  return m
}

export function useAgentTurn(sessionId: string | null, messageId: string | null) {
  const qc = useQueryClient()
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

    // Counts the browser's own reconnect attempts instead of recreating the source.
    let reconnects = 0
    // Set on `done`. The server holds the stream open to run titling, so the
    // turn's end and the stream's end are separate events.
    let turnDone = false
    // Set once an error or cancel ended the turn. No `title` follows those,
    // so the terminal `done` can close at once.
    let failed = false

    // Parses one event's JSON. On failure it errors out and returns null so
    // the caller can bail.
    function parse<T>(e: MessageEvent, name: string): T | null {
      try {
        return JSON.parse(e.data) as T
      } catch {
        setError(`Received a malformed ${name} event from the server.`)
        setStatus("error")
        source.close()
        return null
      }
    }

    source.onopen = () => {
      // Full replay follows, drop anything from the previous connection.
      reconnects = 0
      partsRef.current = []
      dirty = false
      setParts([])
      setUsage(null)
      setError(null)
    }
    source.addEventListener("text-delta", (e) => {
      const data = parse<{ delta: string }>(e, "text-delta")
      if (!data) return
      const { delta } = data
      const last = partsRef.current.at(-1)
      if (last?.type === "text") {
        partsRef.current = [...partsRef.current.slice(0, -1), { ...last, text: last.text + delta }]
      } else {
        partsRef.current = [...partsRef.current, { type: "text", text: delta }]
      }
      dirty = true
    })
    source.addEventListener("tool-call", (e) => {
      const data = parse<Omit<ToolCallPart, "type" | "summary">>(e, "tool-call")
      if (!data) return
      // A nested agent's call carries its agent name and the dispatching
      // call's id; an outer call carries neither.
      partsRef.current = [
        ...partsRef.current,
        {
          type: "tool-call",
          id: data.id,
          name: data.name,
          args: data.args,
          summary: "",
          ...(data.agent ? { agent: data.agent, parent_id: data.parent_id } : {}),
        },
      ]
      dirty = true
    })
    source.addEventListener("tool-result", (e) => {
      const data = parse<{ id: string; name?: string; summary: string }>(e, "tool-result")
      if (!data) return
      partsRef.current = partsRef.current.map((part) =>
        part.type === "tool-call" && part.id === data.id ? { ...part, summary: data.summary } : part,
      )
      dirty = true
    })
    source.addEventListener("findings-updated", (e) => {
      const data = parse<{ report_id: string; project_id?: string; name?: string }>(e, "findings-updated")
      if (!data) return
      const part: ReportRefPart = { type: "report-ref", report_id: data.report_id, name: data.name ?? "Findings" }
      // Every block the turn adds fires one event; the chat shows one link
      // to the report, not one per block, so a later event for the same
      // report replaces the chip in place.
      const replaces = partsRef.current.some((p) => p.type === "report-ref" && p.report_id === data.report_id)
      partsRef.current = replaces
        ? partsRef.current.map((p) => (p.type === "report-ref" && p.report_id === data.report_id ? part : p))
        : [...partsRef.current, part]
      // An open report tab reads `keys.report`; the first finding creates
      // the row, which the sidebar and the project overview list.
      void queryClient.invalidateQueries({ queryKey: keys.report(data.report_id) })
      void queryClient.invalidateQueries({ queryKey: keys.reports() })
      if (data.project_id) {
        void queryClient.invalidateQueries({ queryKey: keys.projectContents(data.project_id) })
      }
      dirty = true
    })
    source.addEventListener("change-card", (e) => {
      const data = parse<Omit<ChangeCardPart, "type">>(e, "change-card")
      if (!data) return
      partsRef.current = [
        ...partsRef.current,
        { type: "change-card", files: data.files, from_tree: data.from_tree, to_tree: data.to_tree },
      ]
      dirty = true
    })
    source.addEventListener("figure", (e) => {
      const data = parse<Omit<FigurePart, "type">>(e, "figure")
      if (!data) return
      const part: FigurePart = { type: "figure", ...data }
      // An edit re-attaches under the same figure_id: replace that chip in
      // place instead of appending a second one.
      const replaces = partsRef.current.some((p) => p.type === "figure" && p.figure_id === data.figure_id)
      partsRef.current = replaces
        ? partsRef.current.map((p) => (p.type === "figure" && p.figure_id === data.figure_id ? part : p))
        : [...partsRef.current, part]
      dirty = true
    })
    source.addEventListener("plot", (e) => {
      const data = parse<Omit<PlotPart, "type">>(e, "plot")
      if (!data) return
      partsRef.current = [...partsRef.current, { type: "plot", ...data }]
      dirty = true
    })
    source.addEventListener("custom-figure", (e) => {
      const data = parse<Omit<CustomFigurePart, "type">>(e, "custom-figure")
      if (!data) return
      const part: CustomFigurePart = { type: "custom-figure", ...data }
      // A regenerate re-attaches under the same figure_id: replace that chip
      // in place instead of appending a second one.
      const replaces = partsRef.current.some(
        (p) => p.type === "custom-figure" && p.figure_id === data.figure_id,
      )
      partsRef.current = replaces
        ? partsRef.current.map((p) =>
            p.type === "custom-figure" && p.figure_id === data.figure_id ? part : p,
          )
        : [...partsRef.current, part]
      // Invalidate on every event, not just a same-turn replace: a regenerate
      // fired from a later turn is this stream's first custom-figure event for
      // that figure_id (nothing here to replace), but an open report node's
      // cached query for the same bundle still needs refreshing. A brand-new
      // id has nothing cached yet, so this is free there. Invalidating the
      // figure key alone also covers projectFigureMeta, whose own key extends
      // it with a trailing "meta" segment, matched by the same prefix.
      // `projectFigures` (the picker's list) is a separate key and gets its
      // own invalidation, since a new or regenerated bundle changes what that
      // list shows.
      void queryClient.invalidateQueries({
        queryKey: keys.projectFigure(data.project_id, data.figure_id),
      })
      void queryClient.invalidateQueries({
        queryKey: keys.projectFigures(data.project_id),
      })
      dirty = true
    })
    source.addEventListener("usage", (e) => {
      const data = parse<AgentUsage>(e, "usage")
      if (!data) return
      setUsage(data)
    })
    source.addEventListener("error", (e: MessageEvent) => {
      // A transport drop fires the same event type without a payload. The
      // browser retries on its own, so just count it, unless the source is
      // already closed or the reconnect cap is hit, then error at once.
      if (!e.data) {
        // After `done`, the server closing the stream is the normal end of a
        // turn without a `title` event, so end quietly instead of reconnecting.
        if (turnDone) {
          source.close()
          return
        }
        if (source.readyState === EventSource.CLOSED || ++reconnects > MAX_RECONNECTS) {
          source.close()
          setError("Connection to the assistant was lost.")
          setStatus("error")
        }
        return
      }
      const data = parse<{ kind?: string; message: string }>(e, "error")
      if (!data) return
      failed = true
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
      // Keep the source open: a first exchange follows `done` with a `title`
      // event once titling lands, and the server closes the stream after it.
      // A failed or cancelled turn gets no `title`, so it closes at once.
      if (failed) {
        source.close()
        return
      }
      turnDone = true
    })
    source.addEventListener("title", (e) => {
      const data = parse<{ session_title: string | null; project_name: string | null; project_id: string }>(
        e,
        "title",
      )
      if (!data) return
      applyGeneratedTitles(qc, {
        sessionId,
        sessionTitle: data.session_title,
        projectName: data.project_name,
        projectId: data.project_id,
      })
      source.close()
    })

    return () => {
      clearInterval(flushTimer)
      source.close()
    }
  }, [qc, sessionId, messageId])

  return { parts, status, usage, error }
}
