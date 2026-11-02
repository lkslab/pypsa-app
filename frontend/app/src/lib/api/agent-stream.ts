/** Typed SSE stream of one agent turn, replayed from the log start on reconnect, whose open `message` frame replaces state without firing tool effects. */
import { useQueryClient, type QueryClient } from "@tanstack/react-query"
import { useEffect, useRef, useState } from "react"
import type { MessagePart, TokenUsage, TurnOutcome, WireFrame } from "./client"
import { applyProjectName, applySessionTitle } from "./queries/agent"
import { effectKeys, type ToolEffectContext } from "./tool-effects"

const MAX_RECONNECTS = 5

export type AgentTurnStatus = "idle" | "streaming" | TurnOutcome

type Handlers = { [K in WireFrame["event"]]: (data: Extract<WireFrame, { event: K }>) => void }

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
    // Not cleared in `onopen`, since a resume can redeliver a tool-result this client already handled.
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
      message: ({ message }) => {
        if (message.id !== messageId) return
        if (message.status === "queued" || message.status === "streaming") {
          partsRef.current = message.parts.parts ?? []
          publish()
          return
        }
        publish()
        // A turn that recorded no counts has no usage to show.
        setUsage(
          message.input_tokens != null && message.output_tokens != null
            ? {
                input_tokens: message.input_tokens,
                output_tokens: message.output_tokens,
                cache_read_tokens: message.cache_read_tokens,
                cache_write_tokens: message.cache_write_tokens,
              }
            : null,
        )
        const { failure } = message
        setError(failure?.message ?? null)
        // A provider 4xx other than 429 is a settings fault, so a resend cannot help.
        const code = failure?.status
        setConfigError(
          failure?.kind === "provider" &&
            typeof code === "number" &&
            code >= 400 &&
            code < 500 &&
            code !== 429,
        )
        setStatus(message.status)
        source.close()
      },
      "text-delta": ({ message_id, delta }) => {
        if (message_id !== messageId) return
        const last = partsRef.current.at(-1)
        partsRef.current =
          last?.type === "text"
            ? [...partsRef.current.slice(0, -1), { ...last, text: last.text + delta }]
            : [...partsRef.current, { type: "text", text: delta }]
        dirty = true
      },
      part: ({ message_id, index, part }) => {
        if (message_id !== messageId) return
        const next = [...partsRef.current]
        if (index >= next.length) next.push(part)
        else next[index] = part
        partsRef.current = next
        dirty = true
      },
      "tool-result": (data) => {
        if (data.message_id !== messageId) return
        partsRef.current = partsRef.current.map((part) =>
          part.type === "tool-call" && part.id === data.id ? { ...part, summary: data.summary } : part,
        )
        if (ctxRef.current && !firedToolIds.has(data.id)) {
          firedToolIds.add(data.id)
          for (const queryKey of effectKeys(data.touched, ctxRef.current))
            void qcRef.current.invalidateQueries({ queryKey })
        }
        dirty = true
      },
      session: ({ name }) => applySessionTitle(qcRef.current, sessionId, name),
      project: ({ project_id, name }) =>
        applyProjectName(qcRef.current, project_id, name),
      // The detail poll carries the monitor list.
      monitors: () => {},
    }

    source.onopen = () => {
      // A reconnect replays from the log start; the open `message` frame resets the parts.
      reconnects = 0
    }
    // A transport drop carries no payload, so count it unless the source is closed or the cap is hit.
    source.onerror = () => {
      if (source.readyState === EventSource.CLOSED || ++reconnects > MAX_RECONNECTS) {
        source.close()
        setError("Connection to the assistant was lost.")
        setStatus("error")
      }
    }
    function listen<K extends WireFrame["event"]>(name: K) {
      source.addEventListener(name, (e) => {
        let data: Extract<WireFrame, { event: K }>
        try {
          data = JSON.parse((e as MessageEvent<string>).data) as Extract<WireFrame, { event: K }>
        } catch {
          setError(`Received a malformed ${name} event from the server.`)
          setStatus("error")
          source.close()
          return
        }
        handlers[name](data)
      })
    }
    for (const name of Object.keys(handlers) as WireFrame["event"][]) listen(name)

    return () => {
      clearInterval(flushTimer)
      source.close()
    }
  }, [sessionId, messageId])

  return { parts, status, usage, error, configError }
}
