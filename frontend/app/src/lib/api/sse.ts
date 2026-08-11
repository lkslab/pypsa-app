import { useCallback, useEffect, useRef, useState } from "react"

const MAX_LINES = 5000
const MAX_RECONNECTS = 5

export type SseStatus = "connecting" | "open" | "done" | "error" | "idle"

/**
 * Subscribe to a text/event-stream endpoint, keeping a bounded ring buffer of
 * received lines. Handles the backend's `done` event and reconnects with a cap.
 *
 * `dropped` counts lines the ring buffer discarded, because the start of a log
 * is where the failure usually is and silently losing it reads as a short log
 * rather than a truncated one. `reconnect` re-opens a stream that gave up.
 */
export function useEventSource(url: string | null) {
  const [lines, setLines] = useState<string[]>([])
  const [status, setStatus] = useState<SseStatus>("idle")
  const [dropped, setDropped] = useState(0)
  const [nonce, setNonce] = useState(0)
  const bufferRef = useRef<string[]>([])
  const droppedRef = useRef(0)

  const reconnect = useCallback(() => setNonce((n) => n + 1), [])

  useEffect(() => {
    if (!url) {
      setStatus("idle")
      return
    }
    bufferRef.current = []
    droppedRef.current = 0
    setLines([])
    setDropped(0)
    setStatus("connecting")

    // a reconnect keeps the buffer, so an upstream that replays the log
    // from the start duplicates lines; needs Last-Event-ID carried through the
    // backend's proxy to snakedispatch before this can dedupe

    let source: EventSource | null = null
    let reconnects = 0
    let flushTimer: ReturnType<typeof setInterval> | null = null
    let retryTimer: ReturnType<typeof setTimeout> | null = null
    let closed = false

    // Only copy the buffer when something arrived — an idle stream would otherwise
    // hand the log view a new 5000-element array four times a second.
    let dirty = false
    const flush = () => {
      if (!dirty) return
      dirty = false
      setLines([...bufferRef.current])
      setDropped(droppedRef.current)
    }

    const push = (text: string) => {
      const buf = bufferRef.current
      buf.push(...text.split("\n"))
      if (buf.length > MAX_LINES) {
        droppedRef.current += buf.length - MAX_LINES
        buf.splice(0, buf.length - MAX_LINES)
      }
      dirty = true
    }

    const connect = () => {
      if (closed) return
      source = new EventSource(url, { withCredentials: true })
      source.onopen = () => {
        // The cap is on consecutive failures to reconnect, not on drops over the
        // life of the stream — a long run on a flaky link would otherwise give up.
        reconnects = 0
        setStatus("open")
      }
      source.onmessage = (e) => push(e.data)
      source.addEventListener("done", () => {
        closed = true
        flush()
        setStatus("done")
        source?.close()
      })
      source.onerror = () => {
        source?.close()
        if (closed) return
        if (reconnects++ < MAX_RECONNECTS) {
          setStatus("connecting")
          retryTimer = setTimeout(connect, Math.min(1000 * 2 ** reconnects, 10000))
        } else {
          setStatus("error")
        }
      }
    }

    connect()
    flushTimer = setInterval(flush, 250)

    return () => {
      closed = true
      source?.close()
      if (flushTimer) clearInterval(flushTimer)
      if (retryTimer) clearTimeout(retryTimer)
    }
  }, [url, nonce])

  return { lines, status, dropped, reconnect }
}
