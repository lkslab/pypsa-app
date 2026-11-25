/**
 * The one EventSource primitive of the data layer. Internal to lib/api: callers
 * use a hook built on it (`useLogStream`), never this file.
 *
 * It owns the reconnect policy: a transient drop (readyState CONNECTING) is
 * left to the browser, a fatal close (CLOSED) is reopened here with a capped
 * exponential backoff and no attempt limit, since a long run on a flaky link
 * should stay live however often it recovers.
 */

export type StreamStatus = "connecting" | "open" | "closed"

export interface StreamHandlers {
  /** Event names to subscribe; unnamed frames arrive as `"message"`. */
  events: readonly string[]
  onEvent(name: string, data: string, id: string): void
  onOpen?(): void
  onStatus?(status: StreamStatus): void
}

export interface StreamHandle {
  close(): void
  /** Close and reopen on the backoff schedule. */
  reconnect(): void
  /** The caller's state is in sync with the stream: the next forced reconnect starts from the base delay. */
  markSynced(): void
  readonly status: StreamStatus
}

/** The first reconnect delay, doubling per attempt. */
export const RECONNECT_BASE_MS = 1000

const retryDelay = (attempts: number) => Math.min(RECONNECT_BASE_MS * 2 ** attempts, 10000)

export function openStream(url: string, handlers: StreamHandlers): StreamHandle {
  let source: EventSource | null = null
  let timer: ReturnType<typeof setTimeout> | null = null
  let attempts = 0
  // Caller-forced reconnects keep backing off across opens; only `markSynced()` resets it, so a snapshot that keeps failing
  // does not reconnect once a second while frames still arrive.
  let forced = 0
  let stopped = false
  let status: StreamStatus = "connecting"

  const setStatus = (next: StreamStatus) => {
    if (status === next) return
    status = next
    handlers.onStatus?.(next)
  }

  const scheduleReopen = (delay: number) => {
    if (timer) clearTimeout(timer)
    setStatus("connecting")
    timer = setTimeout(connect, delay)
  }

  function connect() {
    timer = null
    if (stopped) return
    const es = new EventSource(url, { withCredentials: true })
    source = es
    es.onopen = () => {
      if (source !== es) return
      attempts = 0
      setStatus("open")
      handlers.onOpen?.()
    }
    es.onerror = () => {
      if (source !== es || stopped) return
      if (es.readyState === EventSource.CLOSED) {
        es.close()
        source = null
        scheduleReopen(retryDelay(attempts++))
      } else {
        setStatus("connecting")
      }
    }
    for (const name of handlers.events) {
      es.addEventListener(name, (e) => {
        if (source !== es) return
        const m = e as MessageEvent
        handlers.onEvent(name, m.data, m.lastEventId)
      })
    }
  }

  connect()

  return {
    close() {
      stopped = true
      if (timer) clearTimeout(timer)
      timer = null
      source?.close()
      source = null
      setStatus("closed")
    },
    reconnect() {
      if (stopped) return
      source?.close()
      source = null
      scheduleReopen(retryDelay(forced++))
    },
    markSynced() {
      forced = 0
    },
    get status() {
      return status
    },
  }
}
