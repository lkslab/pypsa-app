/**
 * Live span updates for one session, over `GET /api/sessions/{id}/live`.
 * Owns the `EventSource`'s lifecycle and returns only a status for the
 * header's live chip. The interesting side effect is invalidating the cache
 * whenever a turn finishes tracing, so the timeline and trace tab pick it up
 * through their normal queries rather than this hook threading data through
 * props.
 */
import { useEffect, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { keys } from "@/lib/api/queries/keys"

export type LiveStatus = "connecting" | "live" | "closed"

/** The store's `TURN_SPAN_NAME`, a turn's outermost span, which ends (and so
 * is attributed and published) only once the whole turn has finished. */
const TURN_SPAN_NAME = "turn"

export function useLiveSpans(sessionId: string): LiveStatus {
  const queryClient = useQueryClient()
  const [status, setStatus] = useState<LiveStatus>("connecting")
  // Reset to `connecting` during render rather than in the effect below when
  // `sessionId` changes (React's documented pattern for adjusting state to a
  // prop change) - the effect only ever calls `setStatus` from an event
  // listener, never synchronously on every run.
  const [subscribedTo, setSubscribedTo] = useState(sessionId)
  if (sessionId !== subscribedTo) {
    setSubscribedTo(sessionId)
    setStatus("connecting")
  }

  useEffect(() => {
    const source = new EventSource(`/api/sessions/${sessionId}/live`)

    const handleOpen = () => setStatus("live")
    const handleError = () => setStatus("closed")
    const handleSpan = (event: MessageEvent<string>) => {
      const span = JSON.parse(event.data) as { name: string }
      if (span.name !== TURN_SPAN_NAME) return
      // `keys.turns(id)` is a prefix of every `keys.spans(id, messageId)` key
      // (both nest under `["session", id, "turns"]`), so this one call also
      // invalidates every turn's already-fetched span tree.
      queryClient.invalidateQueries({ queryKey: keys.turns(sessionId) })
      queryClient.invalidateQueries({ queryKey: keys.session(sessionId) })
    }

    source.addEventListener("open", handleOpen)
    source.addEventListener("error", handleError)
    source.addEventListener("span", handleSpan)

    return () => {
      source.removeEventListener("open", handleOpen)
      source.removeEventListener("error", handleError)
      source.removeEventListener("span", handleSpan)
      source.close()
    }
  }, [sessionId, queryClient])

  return status
}
