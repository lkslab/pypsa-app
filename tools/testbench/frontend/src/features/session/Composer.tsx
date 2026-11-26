/**
 * The session page's composer, sending free text as the acting user, or
 * handing off to a packaged persona and letting the sim draft the next line.
 * Both paths post to the same SSE relay (`compose`/`sim-reply`) and read the
 * stream by hand with `readSse`, since `EventSource` can't POST. On first
 * mount with a router-state `opener` (the shape `useCreateSession` navigates
 * with), the opener sends itself exactly once and the router state is
 * cleared so a reload doesn't resend it.
 */
import { useCallback, useEffect, useRef, useState } from "react"
import { useLocation, useNavigate } from "react-router"
import { useQueryClient } from "@tanstack/react-query"
import { Loader2 } from "lucide-react"
import { Button } from "@/components/ui/button"
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select"
import { Textarea } from "@/components/ui/textarea"
import type { Turn } from "@/lib/api/client"
import { keys, usePersonas, useTurns, type SessionOpener } from "@/lib/api/queries"
import { readSse } from "@/lib/sse"

/** The router-state opener shape that seeds a session's first turn. */
export type Opener = SessionOpener

interface ComposerProps {
  sessionId: string
  opener?: Opener
  /** The Timeline's current selection (falls back to the last turn when
   * nothing is selected, same as `SessionPage`'s own `selectedTurn`). */
  selectedTurn?: Turn
}

interface SimFrame {
  text: string
}

interface ErrorFrame {
  detail?: string
}

/** `runStream`'s outcome on failure: the message to show, and whether the
 * request was provably rejected before anything was posted (`restore: true`,
 * safe to hand the user's text back) versus a failure discovered mid-stream -
 * the server's own `error` frame, or the connection dropping while reading -
 * where the message may already have landed, so a resend would duplicate it. */
interface StreamFailure {
  message: string
  restore: boolean
}

/** "turn 3 · 100 in · 50 out · 1.2s". Missing wall time renders as "–". */
function usageSummary(turnNumber: number, turn: Turn): string {
  const wall = turn.wall_ms === null ? "–" : `${(turn.wall_ms / 1000).toFixed(1)}s`
  return `turn ${turnNumber} · ${turn.usage.input_tokens} in · ${turn.usage.output_tokens} out · ${wall}`
}

async function postJson(path: string, body: unknown): Promise<Response> {
  return fetch(path, {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  })
}

/** `response`'s JSON `{detail}` (the app/console's uniform error shape), or a
 * generic message when the body isn't that shape - a compose/sim-reply
 * failure (stale session, unreachable app, unknown persona, unconfigured
 * sim) answers plain JSON, before any SSE framing starts. */
async function errorDetail(response: Response): Promise<string> {
  try {
    const body: unknown = await response.json()
    const detail = (body as { detail?: unknown } | null)?.detail
    if (typeof detail === "string") return detail
  } catch {
    // Not a JSON body - fall through to the generic message below.
  }
  return response.statusText || `Request failed (${response.status})`
}

export function Composer({ sessionId, opener, selectedTurn }: ComposerProps) {
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const { data: turns } = useTurns(sessionId)
  const { data: personas } = usePersonas()
  // The personas query's fallback body (an unrouted request answers `{}`)
  // isn't a `Persona[]`. Guard rather than trust the type past the network.
  const personaList = Array.isArray(personas) ? personas : []

  const [text, setText] = useState("")
  const [personaKey, setPersonaKey] = useState<string | null>(null)
  const [pendingAction, setPendingAction] = useState<"user" | "sim" | null>(null)
  const streaming = pendingAction !== null
  const [simText, setSimText] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)
  const sentOpener = useRef(false)

  // Default to the first persona once the query resolves - adjusting state
  // during render (React's documented pattern), not in an effect, since
  // there's no external system to synchronize with here.
  if (personaKey === null && personaList.length > 0) {
    setPersonaKey(personaList[0].key)
  }

  const invalidateOnMessage = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: keys.turns(sessionId) })
    queryClient.invalidateQueries({ queryKey: keys.messages(sessionId) })
  }, [queryClient, sessionId])

  const invalidateOnEnd = useCallback(() => {
    queryClient.invalidateQueries({ queryKey: keys.turns(sessionId) })
    queryClient.invalidateQueries({ queryKey: keys.messages(sessionId) })
    queryClient.invalidateQueries({ queryKey: keys.session(sessionId) })
    queryClient.invalidateQueries({ queryKey: keys.artifacts(sessionId) })
    queryClient.invalidateQueries({ queryKey: keys.runs(sessionId) })
    queryClient.invalidateQueries({ queryKey: keys.figures(sessionId) })
  }, [queryClient, sessionId])

  // `setPendingAction` runs synchronously, before the `await` inside, so the
  // composer disables (`streaming` is derived from it) in the same tick as
  // the click that starts a send - `fetchResponse` is the already-in-flight
  // fetch call, not a thunk, so passing it doesn't delay that first
  // synchronous step. Returns a `StreamFailure` on failure or `null` on
  // success, so callers know whether to restore what the user typed/chose.
  const runStream = useCallback(
    async (action: "user" | "sim", fetchResponse: Promise<Response>): Promise<StreamFailure | null> => {
      setPendingAction(action)
      setError(null)
      let midStreamError: string | null = null
      try {
        const response = await fetchResponse
        if (!response.ok) return { message: await errorDetail(response), restore: true }
        await readSse(response, (event, data) => {
          if (event === "sim") {
            setSimText((data as SimFrame).text)
          } else if (event === "message") {
            invalidateOnMessage()
          } else if (event === "error") {
            midStreamError = (data as ErrorFrame).detail ?? "Something went wrong."
          }
        })
        return midStreamError === null ? null : { message: midStreamError, restore: false }
      } catch (err) {
        const message = err instanceof Error ? err.message : "Something went wrong."
        return { message, restore: false }
      } finally {
        invalidateOnEnd()
        setPendingAction(null)
        setSimText(null)
      }
    },
    [invalidateOnMessage, invalidateOnEnd],
  )

  const sendAsUser = useCallback(
    async (content: string): Promise<void> => {
      setText("")
      const failure = await runStream("user", postJson(`/api/sessions/${sessionId}/compose`, { content }))
      if (failure !== null) {
        if (failure.restore) setText(content)
        setError(failure.message)
      }
    },
    [runStream, sessionId],
  )

  const letSimAnswer = useCallback(
    async (persona: string): Promise<void> => {
      const failure = await runStream("sim", postJson(`/api/sessions/${sessionId}/sim-reply`, { persona }))
      if (failure !== null) setError(failure.message)
    },
    [runStream, sessionId],
  )

  useEffect(() => {
    // Fires once per mount. `opener` is the router state this session page
    // was navigated with, fixed for the component's lifetime, and the ref
    // guard survives a re-render even before the state clear below commits.
    if (opener === undefined || sentOpener.current) return
    sentOpener.current = true
    navigate(location.pathname, { replace: true, state: null })
    void (async () => {
      if (opener.kind === "text") {
        await sendAsUser(opener.text)
      } else {
        setPersonaKey(opener.key)
        await letSimAnswer(opener.key)
      }
    })()
  }, [opener, location.pathname, navigate, sendAsUser, letSimAnswer])

  const send = () => {
    const content = text.trim()
    if (!content || streaming) return
    void sendAsUser(content)
  }

  const simAnswer = () => {
    if (!personaKey || streaming) return
    void letSimAnswer(personaKey)
  }

  // Falls back to the last turn when nothing is selected, matching
  // `SessionPage`'s own default-selection behavior.
  const activeTurn = selectedTurn ?? turns?.at(-1)
  const activeIndex = turns && activeTurn ? turns.findIndex((t) => t.message_id === activeTurn.message_id) : -1
  const summary = activeTurn && activeIndex >= 0 ? usageSummary(activeIndex + 1, activeTurn) : undefined
  const personaItems = personaList.map((p) => ({ value: p.key, label: p.label }))
  const showingSimText = streaming && simText !== null

  return (
    <div className="flex shrink-0 flex-col gap-2 border-t border-border p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex min-w-0 flex-wrap items-center gap-2">
          <Select value={personaKey} onValueChange={setPersonaKey} items={personaItems}>
            <SelectTrigger aria-label="Persona" size="sm">
              <SelectValue placeholder="Choose a persona" />
            </SelectTrigger>
            <SelectContent>
              {personaItems.map((item) => (
                <SelectItem key={item.value} value={item.value}>
                  {item.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <Button type="button" variant="outline" size="sm" disabled={!personaKey || streaming} onClick={simAnswer}>
            {pendingAction === "sim" && <Loader2 className="size-3.5 animate-spin" />}
            Let the sim answer
          </Button>
        </div>
        {summary && <span className="font-mono text-xs text-muted-foreground">{summary}</span>}
      </div>
      {error && <p className="text-sm text-destructive">{error}</p>}
      <div className="flex items-end gap-2">
        <Textarea
          rows={2}
          className="flex-1"
          placeholder="Send a message as the user…"
          value={showingSimText ? (simText ?? "") : text}
          onChange={(e) => setText(e.target.value)}
          disabled={streaming}
        />
        <Button type="button" disabled={streaming || text.trim().length === 0} onClick={send}>
          {pendingAction === "user" && <Loader2 className="size-4 animate-spin" />}
          Send as user
        </Button>
      </div>
    </div>
  )
}
