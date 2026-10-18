/** Typed SSE stream of one agent turn, resumed by cursor.
 *
 * Every server event carries `id: <seq>`, so the browser's native EventSource
 * reconnect sends `Last-Event-ID` and the server resumes strictly after it.
 * Accumulated state therefore survives a reconnect and only the missed events
 * fold in. A fresh join mid-turn opens with a `snapshot` of the parts folded
 * so far, which replaces local state without firing tool effects (those calls
 * ran before this viewer joined). `done` is always the last event and closes
 * the source; a `title` event, when there is one, arrives before it.
 *
 * The events are `WireEvent` from the generated schema, and the fold is three
 * generic moves: merge a delta into a trailing text part, set a part by
 * index, patch a tool call by id. The backend's sink owns identity (which
 * index a re-sent chart lands on); nothing here knows part kinds or tools.
 */
import { useQueryClient, type QueryClient } from "@tanstack/react-query"
import { useEffect, useRef, useState } from "react"
import type { MessagePart, TokenUsage, TurnOutcome, WireEvent } from "./client"
import { applyGeneratedTitles } from "./queries/agent"
import { effectKeys, type ToolEffectContext } from "./tool-effects"

const MAX_RECONNECTS = 5

export type AgentTurnStatus = "idle" | "streaming" | TurnOutcome

type Handlers = { [K in WireEvent["event"]]: (data: Extract<WireEvent, { event: K }>) => void }

export function useAgentTurn(
  sessionId: string | null,
  messageId: string | null,
  ctx?: ToolEffectContext,
) {
  const [parts, setParts] = useState<MessagePart[]>([])
  const [status, setStatus] = useState<AgentTurnStatus>("idle")
  const [usage, setUsage] = useState<TokenUsage | null>(null)
  const [error, setError] = useState<string | null>(null)
  // A provider refusal of the model settings, shown verbatim and not retryable.
  const [configError, setConfigError] = useState(false)
  // Events land faster than a render is worth, so they fold into a ref and the
  // flush timer publishes a fresh array.
  const partsRef = useRef<MessagePart[]>([])
  // Read inside the stream effect without tearing the connection down when a
  // caller hands in a fresh object identity every render.
  const ctxRef = useRef(ctx)
  ctxRef.current = ctx
  // Same ref pattern for the query client: read from the context provider,
  // not the app's module-level singleton, so a test can render against its
  // own isolated client instead of clearing the shared one between tests.
  const qc = useQueryClient()
  const qcRef = useRef<QueryClient>(qc)
  qcRef.current = qc

  useEffect(() => {
    if (!sessionId || !messageId) {
      setStatus("idle")
      return
    }
    partsRef.current = []
    setParts([])
    setUsage(null)
    setError(null)
    setConfigError(false)
    setStatus("streaming")
    // One fired set per message id, deliberately not cleared in `onopen`: a
    // resume can redeliver a tool-result around the cursor, and one this
    // client already invalidated for must not re-fire.
    const firedToolIds = new Set<string>()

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

    const handlers: Handlers = {
      snapshot: (data) => {
        partsRef.current = data.parts
        publish()
      },
      "text-delta": ({ delta }) => {
        const last = partsRef.current.at(-1)
        partsRef.current =
          last?.type === "text"
            ? [...partsRef.current.slice(0, -1), { ...last, text: last.text + delta }]
            : [...partsRef.current, { type: "text", text: delta }]
        dirty = true
      },
      part: ({ index, part }) => {
        const next = [...partsRef.current]
        if (index >= next.length) next.push(part)
        else next[index] = part
        partsRef.current = next
        dirty = true
      },
      "tool-result": (data) => {
        partsRef.current = partsRef.current.map((part) =>
          part.type === "tool-call" && part.id === data.id ? { ...part, summary: data.summary } : part,
        )
        // A resume can redeliver a tool-result this client already handled.
        if (ctxRef.current && !firedToolIds.has(data.id)) {
          firedToolIds.add(data.id)
          for (const queryKey of effectKeys(data.touched, ctxRef.current))
            void qcRef.current.invalidateQueries({ queryKey })
        }
        dirty = true
      },
      usage: ({ event: _event, ...counts }) => setUsage(counts),
      title: (data) =>
        applyGeneratedTitles(qcRef.current, {
          sessionId,
          sessionTitle: data.session_title,
          projectName: data.project_name,
          projectId: data.project_id,
        }),
      failure: (data) => {
        setError(data.message)
        // A provider 4xx other than 429 means the model or its credentials are
        // wrong, so a resend cannot help and the admin has to fix the settings.
        const { status: code } = data
        setConfigError(
          data.kind === "provider" && typeof code === "number" && code >= 400 && code < 500 && code !== 429,
        )
      },
      done: (data) => {
        publish()
        setStatus(data.outcome)
        source.close()
      },
    }

    source.onopen = () => {
      // A reconnect resumes after Last-Event-ID, so state is kept.
      reconnects = 0
    }
    // A transport drop carries no payload. The browser retries on its own, so
    // just count it, unless the source is already closed or the cap is hit.
    source.onerror = () => {
      if (source.readyState === EventSource.CLOSED || ++reconnects > MAX_RECONNECTS) {
        source.close()
        setError("Connection to the assistant was lost.")
        setStatus("error")
      }
    }
    for (const name of Object.keys(handlers) as WireEvent["event"][]) {
      source.addEventListener(name, (e) => {
        let data: WireEvent
        try {
          data = JSON.parse((e as MessageEvent<string>).data) as WireEvent
        } catch {
          setError(`Received a malformed ${name} event from the server.`)
          setStatus("error")
          source.close()
          return
        }
        ;(handlers[name] as (d: WireEvent) => void)(data)
      })
    }

    return () => {
      clearInterval(flushTimer)
      source.close()
    }
  }, [sessionId, messageId])

  return { parts, status, usage, error, configError }
}
